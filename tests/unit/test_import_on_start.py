"""`infdb.sh start` runs the import only when INFDB_IMPORT_ON_START=true (#111).

Runs the real infdb.sh in a temporary copy of the repository layout with a fake
docker that records its calls, so neither Docker nor a database is needed.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Records every call with the profiles it sees; the importer run exits with FAKE_IMPORT_EXIT.
FAKE_DOCKER = """#!/bin/sh
echo "COMPOSE_PROFILES=$COMPOSE_PROFILES $*" >> "$DOCKER_CALLS"
case "$*" in
    *--exit-code-from*) exit "${FAKE_IMPORT_EXIT:-0}" ;;
esac
"""

IMPORTER_RUN = "compose --profile import up --pull never --exit-code-from infdb-import infdb-import"
BACKGROUND_UP = "COMPOSE_PROFILES=db compose up --pull never --no-recreate -d --wait --remove-orphans"


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class ImportOnStartTest(unittest.TestCase):
    def start(self, *args, profiles="db", switch=None, import_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for path in ("services/infdb-db/compose.yml", "services/infdb-import/compose.yml"):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text("services: {}\n")
            shutil.copy(ROOT / "infdb.sh", repo / "infdb.sh")
            (repo / "configs").mkdir()
            (repo / "configs/config-infdb-import.yml.template").write_text("infdb-import: {}\n")
            env_lines = [f"COMPOSE_PROFILES={profiles}", "BASE_NAME=test"]
            if switch is not None:
                env_lines.append(f"INFDB_IMPORT_ON_START={switch}")
            (repo / ".env").write_text("\n".join(env_lines) + "\n")

            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            (fake_bin / "docker").write_text(FAKE_DOCKER)
            (fake_bin / "docker").chmod(0o755)
            calls = Path(tmp) / "calls"
            calls.touch()
            env = {
                "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
                "HOME": tmp,
                "DOCKER_CALLS": str(calls),
                "FAKE_IMPORT_EXIT": str(import_exit),
            }
            result = subprocess.run(
                ["bash", str(repo / "infdb.sh"), "start", *args], env=env, capture_output=True, text=True
            )
            self.config_created = (repo / "configs/config-infdb-import.yml").exists()
            return result, calls.read_text().splitlines()

    def importer_runs(self, calls):
        return [call for call in calls if IMPORTER_RUN in call]

    def test_start_without_switch_does_not_import(self):
        for switch in (None, "false"):
            with self.subTest(switch=switch):
                result, calls = self.start(switch=switch)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("COMPOSE_PROFILES=db compose up --pull never -d", calls)
                self.assertEqual(self.importer_runs(calls), [])
                self.assertFalse(self.config_created)

    def test_switch_starts_services_then_imports_once(self):
        for profiles in ("db", "db,import"):
            with self.subTest(profiles=profiles):
                result, calls = self.start(profiles=profiles, switch="true")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                # Other services run in the background, the importer exactly once in the foreground.
                self.assertIn(BACKGROUND_UP, calls)
                self.assertEqual(len(self.importer_runs(calls)), 1)
                self.assertLess(
                    calls.index(BACKGROUND_UP),
                    calls.index(self.importer_runs(calls)[0]),
                )
                self.assertTrue(self.config_created)
                self.assertIn("Successfully started InfDB", result.stdout)

    def test_failed_import_fails_start(self):
        result, calls = self.start(switch="true", import_exit=3)
        self.assertEqual(result.returncode, 3)
        self.assertEqual(len(self.importer_runs(calls)), 1)
        self.assertNotIn("Successfully started InfDB", result.stdout)

    def test_switch_is_ignored_for_start_with_arguments(self):
        result, calls = self.start("", switch="true")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("COMPOSE_PROFILES=db compose up --pull never", calls)
        self.assertEqual(self.importer_runs(calls), [])
        self.assertIn("run './infdb.sh import' instead", result.stdout)


if __name__ == "__main__":
    unittest.main()
