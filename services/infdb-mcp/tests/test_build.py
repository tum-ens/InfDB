"""Check the immutable build inputs without Docker or registry access."""

import re
import shlex
import tomllib
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1]


class BuildTest(unittest.TestCase):
    def test_container_requires_lock_and_an_immutable_base(self):
        lines = (SERVICE / "Dockerfile").read_text().splitlines()
        image = shlex.split(next(line for line in lines if line.startswith("FROM ")))[1]
        self.assertRegex(image, r"^ghcr\.io/astral-sh/uv:[^@]+@sha256:[0-9a-f]{64}$")
        copies = [shlex.split(line)[1:-1] for line in lines if line.startswith("COPY ")]
        self.assertIn(["pyproject.toml", "uv.lock"], copies)
        sync = shlex.split(next(line for line in lines if line.startswith("RUN uv sync")))
        self.assertIn("--frozen", sync)
        self.assertIn("--no-dev", sync)

    def test_lock_pins_the_complete_dependency_graph_with_hashes(self):
        with (SERVICE / "uv.lock").open("rb") as stream:
            lock = tomllib.load(stream)
        packages = {package["name"]: package for package in lock["package"]}
        self.assertIn("mcp", packages)
        self.assertIn("psycopg", packages)
        self.assertIn("psycopg-binary", packages)
        self.assertEqual(packages["psycopg"]["version"], packages["psycopg-binary"]["version"])
        for package in packages.values():
            with self.subTest(package=package["name"]):
                for dependency in package.get("dependencies", []):
                    self.assertIn(dependency["name"], packages)
                for dependencies in package.get("optional-dependencies", {}).values():
                    for dependency in dependencies:
                        self.assertIn(dependency["name"], packages)
                if package["name"] == "infdb-mcp":
                    continue
                self.assertEqual(package["source"], {"registry": "https://pypi.org/simple"})
                self.assertTrue(package.get("wheels"))
                artifacts = package["wheels"] + ([package["sdist"]] if "sdist" in package else [])
                for artifact in artifacts:
                    self.assertTrue(artifact["url"].startswith("https://files.pythonhosted.org/"))
                    self.assertTrue(re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["hash"]))


if __name__ == "__main__":
    unittest.main()
