"""Tracked files must work on every checkout and must not leak local details."""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# This file holds the examples the patterns must catch.
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()
# Home directories on macOS, Linux and Windows (also with escaped backslashes).
USER_PATH = re.compile(rb"/Users/[^/\s]+|/home/[^/\s]+|\b[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\s]+")
# jovyan is the fixed user inside the Jupyter Docker images, not a person.
ALLOWED_USER_PATHS = {b"/home/jovyan"}


def tracked_files():
    output = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [name for name in output.decode().split("\0") if name]


def tracked_text_files():
    for name in tracked_files():
        path = ROOT / name
        if name != SELF and path.is_file():
            content = path.read_bytes()
            if b"\0" not in content:
                yield name, content


def user_paths(content):
    return [match for match in USER_PATH.findall(content) if match not in ALLOWED_USER_PATHS]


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


class NoLocalUserPathsTest(unittest.TestCase):
    # Paths into a personal home directory do not work elsewhere and reveal user names (e.g. Zotero file fields).
    def test_no_home_directory_paths_in_tracked_files(self):
        found = {name: user_paths(content) for name, content in tracked_text_files()}
        self.assertEqual({name: paths for name, paths in found.items() if paths}, {})

    def test_pattern_matches_home_directories(self):
        content = rb"file = {/Users/jdoe/Zotero/a.pdf} /home/jdoe/x C:\\Users\\jdoe\\x D:\Users\jdoe /home/jovyan/work"
        self.assertEqual(user_paths(content), [b"/Users/jdoe", b"/home/jdoe", rb"C:\\Users\\jdoe", rb"D:\Users\jdoe"])
        self.assertEqual(user_paths(b"~/Zotero/a.pdf /usr/home ./Users/"), [])


if __name__ == "__main__":
    unittest.main()
