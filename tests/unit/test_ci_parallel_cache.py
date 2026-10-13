"""Exercise the real CI configurator without starting an import or creating data volumes."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class ParallelCacheTest(unittest.TestCase):
    def test_shared_cache_keeps_environments_and_import_targets_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            environments = []
            for name in ("a", "b"):
                instance = work / name
                configs = instance / "configs"
                configs.mkdir(parents=True)
                (configs / "config-infdb-import.yml.template").write_text(
                    yaml.safe_dump(
                        {
                            "infdb-import": {
                                "scope": [],
                                "sources": {"plz": {"status": "not-active"}, "bkg": {"status": "not-active"}},
                            }
                        }
                    )
                )
                compose_path = instance / "services/infdb-import/compose.yml"
                compose_path.parent.mkdir(parents=True)
                compose_path.write_text(
                    yaml.safe_dump(
                        {
                            "services": {
                                "infdb-import": {
                                    "image": "infdb/infdb-import:latest",
                                    "environment": ["UV_LINK_MODE=copy", "KEEP_THIS=value"],
                                    "volumes": ["infdb-import-data:/workspaces/data"],
                                }
                            },
                            "volumes": {"infdb-import-data": {"external": True, "name": "test-data"}},
                        }
                    )
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "tests/ci/configure_parallel_instance.py"),
                        "--configs",
                        str(configs),
                        "--scope",
                        "09185149",
                        "--sources",
                        "plz",
                        "--uv-cache-volume",
                        "infdb-ci-fixture-uv-cache",
                        "--instance",
                        name,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                config = yaml.safe_load((configs / "config-infdb-import.yml").read_text())["infdb-import"]
                self.assertEqual(config["scope"], ["09185149"])
                self.assertEqual(config["sources"]["plz"]["status"], "active")
                self.assertEqual(config["sources"]["bkg"]["status"], "not-active")
                compose = yaml.safe_load(compose_path.read_text())
                service = compose["services"]["infdb-import"]
                environment = dict(entry.split("=", 1) for entry in service["environment"])
                self.assertEqual(environment["UV_CACHE_DIR"], "/opt/infdb-ci-python/cache")
                self.assertEqual(environment["UV_LINK_MODE"], "hardlink")
                self.assertEqual(environment["KEEP_THIS"], "value")
                self.assertIn("infdb-import-data:/workspaces/data", service["volumes"])
                self.assertIn("ci-uv-cache:/opt/infdb-ci-python", service["volumes"])
                self.assertEqual(compose["volumes"]["infdb-import-data"], {"external": True, "name": "test-data"})
                self.assertEqual(
                    compose["volumes"]["ci-uv-cache"], {"external": True, "name": "infdb-ci-fixture-uv-cache"}
                )
                environments.append(environment["UV_PROJECT_ENVIRONMENT"])
                subprocess.run(
                    ["docker", "compose", "-f", str(compose_path), "config", "--quiet"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            self.assertEqual(environments, ["/opt/infdb-ci-python/venv-a", "/opt/infdb-ci-python/venv-b"])
