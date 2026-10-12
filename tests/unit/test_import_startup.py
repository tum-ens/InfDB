"""Exercise startup and replacement guards without Docker or a database."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


REPO = Path(__file__).resolve().parents[2]


class ImportReplaceTest(unittest.TestCase):
    def setUp(self):
        # Isolate optional geospatial/DB dependencies, not the entry-point logic.
        spec = importlib.util.spec_from_file_location(
            "import_main", REPO / "services/infdb-import/main.py")
        self.main = importlib.util.module_from_spec(spec)
        state_spec = importlib.util.spec_from_file_location(
            "import_state", REPO / "services/infdb-import/src/import_state.py")
        state = importlib.util.module_from_spec(state_spec)
        state_spec.loader.exec_module(state)
        with patch.dict(sys.modules, {"pyinfdb": MagicMock(), "src": MagicMock(import_state=state)}):
            spec.loader.exec_module(self.main)

    def test_unset_false_and_invalid_values_skip_all_work(self):
        self.main.InfDB.side_effect = AssertionError("Skip must not initialize InfDB")
        for value in (None, "false", "", "0", "1", "yes", "tru"):
            with self.subTest(value=value), patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ["INFDB_IMPORT_REPLACE"] = value
                with self.assertLogs("import_main", level="INFO") as logs:
                    self.assertIsNone(self.main.main())
                self.assertIn("Skipping infdb-import", logs.output[0])
                self.main.InfDB.assert_not_called()
                self.main.bkg.load.assert_not_called()

    def test_true_keeps_existing_cleanup_and_loaders(self):
        infdb = self.main.InfDB.return_value
        infdb.get_toolname.return_value = "infdb-import"
        infdb.get_config_value.return_value = {"sources": {"tabula": {"status": "active"}}}
        infdb.get_db_parameters_dict.return_value = {"epsg": 25832}
        db = infdb.connect.return_value.__enter__.return_value
        db.execute_query.return_value = [(True,)]
        self.main.utils.if_active.return_value = False
        self.main.utils.if_multiprocesing.return_value = False
        processes = []

        def process(**kwargs):
            instance = MagicMock(exitcode=0)
            instance.name = kwargs["name"]
            processes.append(instance)
            return instance

        with patch.dict(os.environ, INFDB_IMPORT_REPLACE=" True "), \
                patch.object(self.main.mp, "Process", side_effect=process), \
                patch.object(self.main.mp, "freeze_support"), \
                patch.object(self.main.import_state, "get_checkpoint", return_value=None):
            self.main.main()
        queries = [call.args[0] for call in db.execute_query.call_args_list]
        self.assertIn("DROP SCHEMA IF EXISTS opendata CASCADE;", queries)
        self.assertIn("DROP SCHEMA IF EXISTS tmp_bld CASCADE;", queries)
        self.assertTrue(any("pg_terminate_backend" in sql for sql in queries))
        self.main.bkg.load.assert_not_called()  # No active BKG in this test config.
        self.main.utils.create_building_tables.assert_called_once_with(infdb=infdb)
        self.assertTrue(processes)
        for instance in processes:
            instance.start.assert_called_once()
        infdb.stop_logger.assert_called_once()

    def test_explicit_modes_still_require_replacement_opt_in(self):
        for mode in ("clean", "update", "remove bkg"):
            with self.subTest(mode=mode), patch.dict(
                    os.environ, INFDB_IMPORT_REPLACE="false", INFDB_IMPORT_MODE=mode):
                self.main.main()
        self.main.InfDB.assert_not_called()

    def test_skipped_script_exits_successfully(self):
        code = (
            "import runpy,sys\nfrom unittest.mock import MagicMock\n"
            "pyinfdb = MagicMock()\n"
            "pyinfdb.InfDB.side_effect = AssertionError('Skip must not initialize InfDB')\n"
            "sys.modules.update({'pyinfdb':pyinfdb, 'src':MagicMock()})\n"
            f"runpy.run_path({str(REPO / 'services/infdb-import/main.py')!r}, "
            "run_name='__main__')\n")
        env = dict(os.environ)
        env.pop("INFDB_IMPORT_REPLACE", None)
        result = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Skipping infdb-import", result.stderr)


class ImportStartupTest(unittest.TestCase):
    def run_start(self, profiles=None, existing_config=None):
        bash = shutil.which("bash")
        if Path("/opt/homebrew/bin/bash").exists():
            bash = "/opt/homebrew/bin/bash"
        with tempfile.TemporaryDirectory(prefix="infdb-startup-") as temp:
            root = Path(temp)
            for relative in ("infdb.sh", ".env.template",
                             "services/infdb-db/compose.yml",
                             "services/infdb-import/compose.yml",
                             "services/infdb-import/compose.db.yml"):
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / relative, target)
            (root / "configs").mkdir()
            (root / "configs/config-infdb-import.yml.template").write_text("{}\n")
            config = root / "configs/config-infdb-import.yml"
            if existing_config is not None:
                config.write_text(existing_config)
            if profiles is not None:
                (root / ".env").write_text(f"COMPOSE_PROFILES={profiles}\n")
            (root / "bin").mkdir()
            fake = root / "bin/docker"
            fake.write_text(
                f"#!{sys.executable}\nimport json,os,sys\n"
                "with open('calls.jsonl', 'a') as out:\n"
                " out.write(json.dumps({'args':sys.argv[1:], "
                "'replace':os.environ.get('INFDB_IMPORT_REPLACE')})+'\\n')\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=str(root / "bin") + os.pathsep + os.environ["PATH"])
            env.pop("INFDB_IMPORT_REPLACE", None)
            result = subprocess.run([bash, "infdb.sh", "start"], cwd=root,
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return ((root / "compose.yml").read_text(),
                    config.read_text() if config.exists() else None,
                    [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()])

    def test_import_profile_prepares_config_and_includes_db_readiness(self):
        compose, configured, calls = self.run_start("db,import")
        self.assertTrue(configured)
        self.assertIn("services/infdb-import/compose.yml", compose)
        self.assertIn("services/infdb-import/compose.db.yml", compose)
        self.assertEqual(calls[-1]["args"], ["compose", "up", "--pull", "never", "-d"])

    def test_external_import_startup_has_no_local_db_dependency(self):
        compose, configured, _ = self.run_start("import")
        self.assertTrue(configured)
        self.assertNotIn("services/infdb-import/compose.db.yml", compose)

    def test_startup_preserves_existing_import_config(self):
        custom = "infdb-import:\n    scope: ['09185149']\n"
        _, configured, _ = self.run_start("db,import", existing_config=custom)
        self.assertEqual(configured, custom)

    def test_generated_env_defaults_to_no_replacement(self):
        compose, configured, calls = self.run_start()
        self.assertFalse(configured)
        self.assertNotIn("infdb-import", compose)
        self.assertEqual(calls[-1]["replace"], "false")


if __name__ == "__main__":
    unittest.main()
