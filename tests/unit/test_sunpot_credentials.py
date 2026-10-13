"""Check Sunpot credential rotation without connecting to CityDB."""

import importlib.util
import os
import runpy

# Runs the real generator help in an isolated Python process.
import subprocess  # nosec B404
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import yaml
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]


def load_exporter():
    spec = importlib.util.spec_from_file_location("sunpot_exporter", ROOT / "tools/sunpot/exporter.py")
    module = importlib.util.module_from_spec(spec)
    with (
        patch.dict(sys.modules, {"pandas": ModuleType("pandas")}),
        patch.dict(os.environ, {"SUNSET_DIR": "/unused"}),
        patch("dotenv.load_dotenv"),
    ):
        spec.loader.exec_module(module)
    return module


class SunpotCredentialsTest(unittest.TestCase):
    def test_rotated_password_reaches_engine_unchanged(self):
        password = "rotated@:/?#%secret"  # nosec B105 - Synthetic credential; engine creation is mocked.
        with patch.dict(os.environ, {"CITYDBV4_PASSWORD": password}):
            exporter = load_exporter()
            with (
                patch.object(exporter, "create_engine") as engine,
                patch.object(exporter.os, "makedirs"),
                patch.object(exporter, "inspect", return_value=SimpleNamespace(get_table_names=lambda **kw: [])),
            ):
                exporter.export_to_csv()
        self.assertEqual(make_url(engine.call_args.args[0]).password, password)

    def test_missing_password_fails_before_engine_creation(self):
        with patch.dict(os.environ, {}, clear=True):
            exporter = load_exporter()
            with (
                patch.object(exporter, "create_engine") as engine,
                patch.object(exporter.os, "makedirs"),
                patch.object(exporter, "inspect", return_value=SimpleNamespace(get_table_names=lambda **kw: [])),
            ):
                with self.assertRaisesRegex(RuntimeError, "CITYDBV4_PASSWORD"):
                    exporter.export_to_csv()
                engine.assert_not_called()

    def test_compose_requires_same_password_for_exporter_and_database(self):
        services = yaml.safe_load((ROOT / "tools/sunpot/docker-compose.yml").read_text())["services"]
        db_password = services["citydbv4"]["environment"]["POSTGRES_PASSWORD"]
        self.assertIn("${CITYDBV4_PASSWORD:?", db_password)
        self.assertEqual(services["export-and-import"]["environment"]["CITYDBV4_PASSWORD"], db_password)
        self.assertIsNone(
            yaml.safe_load((ROOT / "tools/sunpot/config-sunpot.yml.template").read_text())["CITYDBV4_PASSWORD"]
        )

    def test_env_generation_rejects_missing_password_before_writing(self):
        spec = importlib.util.spec_from_file_location("sunpot_generate_env", ROOT / "tools/sunpot/generate-env.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for value in (None, "", "   "):
            with self.subTest(value=value), patch("builtins.open") as output:
                with self.assertRaisesRegex(RuntimeError, "CITYDBV4_PASSWORD") as error:
                    module.generate_env({"CITYDBV4_PASSWORD": value}, "/unused/gml", "/unused/sunset")
                self.assertIn("existing .env", str(error.exception))
                self.assertIn("not read automatically", str(error.exception))
                self.assertIn("tools/sunpot/README.md", str(error.exception))
                output.assert_not_called()

    def test_generator_help_imports_real_package_in_fresh_process(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src/infdb_package")
        # Fixed Python script and help argument; no shell or external services.
        result = subprocess.run(  # nosec B603
            [sys.executable, "-B", str(ROOT / "tools/sunpot/generate-env.py"), "--help"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--import-config", result.stdout)
        self.assertIn("--sunset-dir", result.stdout)

    def test_generator_entry_uses_current_importer_config_and_preserves_mount_paths(self):
        with tempfile.TemporaryDirectory(prefix="sunpot-generator-") as tmp:
            directory = Path(tmp)
            importer_path = directory / "config-infdb-import.yml"
            sunpot_path = directory / "config-sunpot.yml"
            output_path = directory / ".env"
            config = yaml.safe_load((ROOT / "tools/sunpot/config-sunpot.yml.template").read_text())
            # Synthetic credentials; Docker is mocked.
            config.update(  # nosec B106
                CITYDBV4_PASSWORD="test-db-value",
                USERNAME="test-user",
                PASSWORD="test-login-value",
            )
            sunpot_path.write_text(yaml.safe_dump(config))
            importer = yaml.safe_load((ROOT / "configs/config-infdb-import.yml.template").read_text())
            data_dir = directory / "host-data"
            expected_gml = (data_dir / "opendata/lod2/citygml").resolve()
            for gml in ("{infdb-import/path/opendata}/lod2/citygml", str(expected_gml)):
                with self.subTest(gml=gml):
                    importer["infdb-import"]["sources"]["lod2"]["path"]["gml"] = gml
                    importer_path.write_text(yaml.safe_dump(importer))
                    argv = [
                        str(ROOT / "tools/sunpot/generate-env.py"),
                        "--config",
                        str(sunpot_path),
                        "--import-config",
                        str(importer_path),
                        "--data-dir",
                        str(data_dir),
                        "--sunset-dir",
                        "existing-csv",
                        "--output",
                        str(output_path),
                    ]
                    with patch.object(sys, "argv", argv), patch("subprocess.run") as docker:
                        docker.return_value = SimpleNamespace(returncode=0)
                        namespace = runpy.run_path(argv[0], run_name="__main__")
                    self.assertEqual(
                        Path(sys.modules[namespace["InfdbConfig"].__module__].__file__).resolve(),
                        ROOT / "src/infdb_package/pyinfdb/config.py",
                    )
                    docker.assert_called_once()
                    self.assertEqual(
                        docker.call_args.args[0],
                        ["docker", "login", "gitlab.lrz.de:5005", "-u", "test-user", "--password-stdin"],
                    )
                    self.assertEqual(docker.call_args.kwargs["input"], b"test-login-value")
                    self.assertEqual(
                        output_path.read_text(),
                        "".join(
                            f"{key}={value}\n"
                            for key, value in yaml.safe_load(sunpot_path.read_text()).items()
                            if key.isupper()
                        )
                        + f"GML_DIR={os.path.relpath(expected_gml, ROOT)}\nSUNSET_DIR=existing-csv\n",
                    )
                    compose = yaml.safe_load((ROOT / "tools/sunpot/docker-compose.yml").read_text())["services"]
                    mount = compose["import-to-v4"]["volumes"][0].split(":")[0]
                    mount = mount.replace("${GML_DIR}", os.path.relpath(expected_gml, ROOT))
                    self.assertEqual((ROOT / "tools/sunpot" / mount).resolve(), expected_gml)
                    self.assertEqual(compose["export-and-import"]["volumes"][1], "../${SUNSET_DIR}/:/app/${SUNSET_DIR}")

    def test_invalid_importer_path_preserves_existing_env_before_login(self):
        with tempfile.TemporaryDirectory(prefix="sunpot-generator-") as tmp:
            directory = Path(tmp)
            importer_path = directory / "config-infdb-import.yml"
            output_path = directory / ".env"
            output_path.write_text("existing environment\n")
            for value in (None, "", "{missing/path}"):
                with self.subTest(value=value):
                    importer_path.write_text(
                        yaml.safe_dump({"infdb-import": {"sources": {"lod2": {"path": {"gml": value}}}}})
                    )
                    argv = [
                        str(ROOT / "tools/sunpot/generate-env.py"),
                        "--import-config",
                        str(importer_path),
                        "--data-dir",
                        tmp,
                        "--sunset-dir",
                        "existing-csv",
                        "--output",
                        str(output_path),
                    ]
                    with (
                        patch.object(sys, "argv", argv),
                        patch("subprocess.run") as docker,
                        patch("sys.stderr"),
                        self.assertRaises(SystemExit) as error,
                    ):
                        runpy.run_path(argv[0], run_name="__main__")
                    self.assertEqual(error.exception.code, 2)
                    docker.assert_not_called()
                    self.assertEqual(output_path.read_text(), "existing environment\n")


if __name__ == "__main__":
    unittest.main()
