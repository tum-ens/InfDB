"""Check namespace packages, shared imports and complete mypy execution."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def write_file(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("failure", [None, "type", "import"])
def test_checks_namespace_projects_and_continues_after_errors(tmp_path, failure):
    pytest.importorskip("mypy")
    shutil.copyfile(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    write_file(tmp_path, "src/__init__.py", "")
    write_file(tmp_path, "src/infdb_package/pyinfdb/__init__.py", "PACKAGE_VALUE: int = 3\n")
    write_file(tmp_path, "tests/helper.py", "value: int = 1\n")
    write_file(tmp_path, "tools/tools.py", "value: int = 1\n")
    write_file(tmp_path, "tools/sunpot/__init__.py", "")
    write_file(tmp_path, "tools/sunpot/exporter.py", "value: int = 1\n")
    write_file(tmp_path, "tools/sunpot/export_and_import.py", "from tools.sunpot.exporter import value\n")
    for project, value in (("services/infdb-import", 1), ("tools/infdb-metadata", 2)):
        write_file(tmp_path, f"{project}/pyproject.toml", "")
        write_file(tmp_path, f"{project}/src/utils.py", f"def result() -> int:\n    return {value}\n")
        write_file(tmp_path, f"{project}/src/worker.py", "from .utils import result\nanswer: int = result()\n")
        write_file(
            tmp_path,
            f"{project}/main.py",
            "from src.worker import answer\nfrom pyinfdb import PACKAGE_VALUE\nvalue: int = answer + PACKAGE_VALUE\n",
        )
    if failure == "type":
        write_file(tmp_path, "services/infdb-import/src/worker.py", "answer: int = 'wrong type'\n")
    elif failure == "import":
        write_file(
            tmp_path, "services/infdb-import/src/worker.py", "import nonexistent_local_module\nanswer: int = 1\n"
        )
    env = dict(os.environ, PATH=f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    env.pop("MYPYPATH", None)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        ["bash", str(ROOT / "tests" / "ci" / "run_mypy.sh"), f"--cache-dir={tmp_path / 'cache'}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    assert result.returncode == (1 if failure else 0), output
    assert "Source file found twice" not in output
    assert "No parent module" not in output
    assert "Checking services/infdb-import" in output
    assert "Checking tools/infdb-metadata" in output
    if failure == "type":
        assert "Incompatible types in assignment" in output
    elif failure == "import":
        assert 'module named "nonexistent_local_module"' in output
