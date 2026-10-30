"""Tracked files must work on every checkout and must not leak local details."""

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def tracked_files():
    output = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [name for name in output.decode().split("\0") if name]


def case_collisions(names):
    """Return groups of paths that differ only in letter case."""
    groups = {}
    for name in names:
        groups.setdefault(name.casefold(), []).append(name)
    return sorted(sorted(group) for group in groups.values() if len(group) > 1)


class CaseCollisionTest(unittest.TestCase):
    # macOS and Windows check out case-insensitively, so one of two such paths would silently replace the other.
    def test_no_tracked_paths_differ_only_in_case(self):
        self.assertEqual(case_collisions(tracked_files()), [])

    def test_detects_a_collision(self):
        self.assertEqual(case_collisions(["a/Logo.png", "a/logo.png", "b.png"]), [["a/Logo.png", "a/logo.png"]])


if __name__ == "__main__":
    unittest.main()
