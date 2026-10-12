"""Exercise CI suite discovery and project isolation without services."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[1] / "ci" / "run_tests.sh"


def write_suite(root, project, value):
    base = root / project
    (base / "tests").mkdir(parents=True)
    (base / "src").mkdir()
    (base / "src" / "__init__.py").write_text(f"VALUE = {value!r}\n", encoding="utf-8")
    (base / "tests" / "test_suite.py").write_text(
        "import unittest\n"
        "from src import VALUE\n"
        "class ProjectTest(unittest.TestCase):\n"
        "    def test_local_package(self):\n"
        f"        self.assertEqual(VALUE, {value!r})\n",
        encoding="utf-8",
    )
    # These must never run, even if a DB happens to be available.
    (base / "tests" / "test_db.py").write_text(
        "import pytest\n"
        "@pytest.mark.integration\n"
        "def test_database():\n"
        "    raise AssertionError('database test ran')\n"
        "@pytest.mark.e2e\n"
        "def test_stack():\n"
        "    raise AssertionError('stack test ran')\n",
        encoding="utf-8",
    )
    return base / "tests" / "test_suite.py"


@pytest.mark.parametrize("failing_project", [None, ".", "tools/ro-heat", "services/infdb-import"])
def test_discovers_isolated_suites_and_propagates_failures(tmp_path, failing_project):
    suites = {
        project: write_suite(tmp_path, project, project)
        for project in (".", "tools/ro-heat", "services/infdb-import")
    }
    if failing_project:
        with suites[failing_project].open("a", encoding="utf-8") as suite:
            suite.write("    def test_failure(self):\n        self.fail('suite failure')\n")
    env = dict(os.environ, PATH=f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    # Synthetic projects supply their own src; do not inherit repository imports.
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTEST_ADDOPTS"] = "-p no:cacheprovider"
    result = subprocess.run(
        ["bash", str(RUNNER)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == (1 if failing_project else 0), result.stdout + result.stderr
    if failing_project:
        assert "suite failure" in result.stdout
    else:
        assert result.stdout.count("1 passed") == 3
