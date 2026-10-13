"""Offline shell checks; real Compose model validation requires an explicit opt-in."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class ImportComposeTest(unittest.TestCase):
    repo = Path(__file__).resolve().parents[2]

    def run_import(self, profiles="db", exit_code=0, extra=(), validate=None):
        bash = shutil.which("bash")
        if Path("/opt/homebrew/bin/bash").exists():
            bash = "/opt/homebrew/bin/bash"
        # The wrapper uses Bash associative arrays and therefore needs Bash 4+.
        with tempfile.TemporaryDirectory(prefix="infdb-import-") as temp:
            root = Path(temp)
            shutil.copy(self.repo / "infdb.sh", root)
            for relative in (
                "services/infdb-db/compose.yml",
                "services/infdb-import/compose.yml",
                "services/infdb-import/compose.db.yml",
            ):
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(self.repo / relative, target)
            (root / "configs").mkdir()
            (root / "configs/config-infdb-import.yml").write_text("{}")
            (root / ".env").write_text(
                f"COMPOSE_PROFILES={profiles}\nBASE_NAME=codex-test\n"
                "SERVICES_POSTGRES_USER=test\nSERVICES_POSTGRES_PASSWORD=test\n"
                "SERVICES_POSTGRES_DB=test\nSERVICES_POSTGRES_EXPOSED_PORT=54329\n"
                "SERVICES_POSTGRES_EPSG=3035\n"
            )
            (root / "bin").mkdir()
            fake = root / "bin/docker"
            fake.write_text(
                "#!/usr/bin/env python3\nimport json,os,sys\nfrom pathlib import Path\n"
                "if sys.argv[1:3] == ['volume', 'create']: sys.exit(0)\n"
                "Path('captured.json').write_text(json.dumps({'args':sys.argv[1:],"
                "'compose':Path('compose.yml').read_text()}))\n"
                "sys.exit(int(os.environ['TEST_IMPORT_EXIT']))\n"
            )
            fake.chmod(0o755)
            env = dict(
                os.environ, PATH=str(root / "bin") + os.pathsep + os.environ["PATH"], TEST_IMPORT_EXIT=str(exit_code)
            )
            result = subprocess.run(
                [bash, "infdb.sh", "import", *extra], cwd=root, env=env, text=True, capture_output=True
            )
            self.assertEqual(result.returncode, exit_code, result.stderr)
            captured = json.loads((root / "captured.json").read_text())
            restored = (root / "compose.yml").read_text()
            (root / "import-compose.yml").write_text(captured["compose"])
            config = validate(root, profiles) if validate else captured["compose"]
            return captured["args"], restored, config

    def test_local_db_includes_healthcheck_overlay(self):
        args, restored, config = self.run_import()
        self.assertIn("services/infdb-db/compose.yml", config)
        self.assertIn("services/infdb-import/compose.db.yml", config)
        self.assertEqual(args, ["compose", "run", "--rm", "--no-deps", "infdb-import"])
        self.assertNotIn("infdb-import", restored)

    def test_external_database_has_no_local_dependency(self):
        _, _, config = self.run_import(profiles="import")
        self.assertNotIn("services/infdb-db/compose.yml", config)
        self.assertNotIn("services/infdb-import/compose.db.yml", config)

    def test_failed_import_restores_configuration_and_preserves_exit_code(self):
        args, restored, _ = self.run_import(exit_code=7, extra=("--no-deps",))
        self.assertEqual(args[-2:], ["--no-deps", "infdb-import"])
        self.assertNotIn("infdb-import", restored)


@unittest.skipUnless(
    os.environ.get("INFDB_TEST_COMPOSE_CLI") == "true",
    "Set INFDB_TEST_COMPOSE_CLI=true to run Docker Compose CLI integration checks",
)
class ImportComposeCLIIntegrationTest(unittest.TestCase):
    def parse_compose(self, root, profiles):
        # config has no service target, so enable the import profile explicitly.
        env = dict(os.environ, COMPOSE_PROFILES=profiles + ",import")
        parsed = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                str(root / ".env"),
                "-f",
                str(root / "import-compose.yml"),
                "config",
                "--format",
                "json",
            ],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(parsed.returncode, 0, parsed.stderr)
        return json.loads(parsed.stdout)

    def test_generated_models(self):
        fixture = ImportComposeTest()
        for profiles in ("db", "import"):
            with self.subTest(profiles=profiles):
                _, _, config = fixture.run_import(profiles=profiles, validate=self.parse_compose)
                if profiles == "db":
                    dependency = config["services"]["infdb-import"]["depends_on"]["postgres"]
                    self.assertEqual(dependency["condition"], "service_healthy")
                    self.assertTrue(dependency["required"])
                    self.assertIn("-h 127.0.0.1", config["services"]["postgres"]["healthcheck"]["test"][1])
                else:
                    self.assertNotIn("postgres", config["services"])
                    self.assertNotIn("depends_on", config["services"]["infdb-import"])


if __name__ == "__main__":
    unittest.main()
