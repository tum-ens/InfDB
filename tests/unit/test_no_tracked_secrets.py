"""Tracked files must not contain access tokens or local credential files."""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# GitLab personal, project and deploy tokens; the prefix is followed by at least 20 token characters.
TOKEN = re.compile(rb"\b(?:glpat|gldt|glptt|glrt)-[A-Za-z0-9_-]{20,}")
LOCAL_ONLY = {"tools/sunpot/.env", "tools/sunpot/config-sunpot.yml"}


def tracked_files():
    output = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [name for name in output.decode().split("\0") if name]


class NoTrackedSecretsTest(unittest.TestCase):
    def test_local_credential_files_are_not_tracked(self):
        self.assertEqual(LOCAL_ONLY & set(tracked_files()), set())

    def test_no_gitlab_token_in_tracked_files(self):
        found = []
        for name in tracked_files():
            path = ROOT / name
            if path.is_file() and TOKEN.search(path.read_bytes()):
                found.append(name)
        self.assertEqual(found, [])

    def test_pattern_matches_a_token(self):
        self.assertIsNotNone(TOKEN.search(b"PASSWORD=glpat-" + b"x" * 20))
        self.assertIsNone(TOKEN.search(b"PASSWORD=glpat-<REDACTED>"))


if __name__ == "__main__":
    unittest.main()
