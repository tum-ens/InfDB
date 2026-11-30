"""The pre-commit UTF-8 check uses ruff's E902 instead of a custom script (#75)."""

import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUFF_REPO = "https://github.com/astral-sh/ruff-pre-commit"

FILES = {
    "utf8.py": ('x = "ä"\n'.encode(), True),
    "utf8_bom.py": (b'\xef\xbb\xbfx = "\xc3\xa4"\n', True),
    "latin1.py": (b'x = "\xe4"\n', False),
    "latin1_cookie.py": (b'# -*- coding: latin-1 -*-\nx = "\xe4"\n', False),
    "utf16.py": ('x = "ä"\n'.encode("utf-16"), False),
}


def utf8_hook():
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    repo = next(repo for repo in config["repos"] if repo["repo"] == RUFF_REPO)
    (hook,) = [hook for hook in repo["hooks"] if hook["name"] == "Check UTF-8 encoding"]
    return repo, hook


class Utf8HookTest(unittest.TestCase):
    def test_hook_pins_the_locked_ruff_version(self):
        repo, hook = utf8_hook()
        lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        (ruff,) = [package for package in lock["package"] if package["name"] == "ruff"]
        self.assertEqual(hook["id"], "ruff-check")
        self.assertEqual(repo["rev"], f"v{ruff['version']}")
        self.assertFalse((ROOT / "tests/ci/encoding_check.py").exists())

    def test_hook_rejects_every_non_utf8_python_file(self):
        _, hook = utf8_hook()
        with tempfile.TemporaryDirectory() as directory:
            for name, (content, valid) in FILES.items():
                path = Path(directory) / name
                path.write_bytes(content)
                with self.subTest(name):
                    # The hook's entry is "ruff check --force-exclude"; pre-commit appends args and file names.
                    result = subprocess.run(
                        [sys.executable, "-m", "ruff", "check", "--force-exclude", "--no-cache", *hook["args"], path],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
