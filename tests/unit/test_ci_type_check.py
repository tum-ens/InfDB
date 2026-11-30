"""The CI job type-check covers every tracked Python file except the listed known gaps (#72)."""

import shlex
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

# Kept out of type-check until their errors are fixed; see the comment in .gitlab-ci.yml.
NOT_CHECKED = ("services/infdb-import/", "tools/sunpot/")


def mypy_targets():
    ci = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    targets = []
    for line in ci["type-check"]["script"]:
        words = shlex.split(line, comments=True)
        if "mypy" in words:
            targets.append(words[-1].rstrip("/"))
    return targets


class TypeCheckCoverageTest(unittest.TestCase):
    def test_every_python_file_is_type_checked(self):
        targets = mypy_targets()
        files = subprocess.run(
            ["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
        unchecked = [
            path
            for path in files
            if not path.startswith(NOT_CHECKED)
            and not any(path == target or path.startswith(f"{target}/") for target in targets)
        ]
        self.assertEqual(unchecked, [])

    def test_targets_exist(self):
        for target in mypy_targets():
            with self.subTest(target):
                self.assertTrue((ROOT / target).exists())


if __name__ == "__main__":
    unittest.main()
