"""INFDB_REQUIRE_DB_TESTS=1 (set in CI) turns a missing INFDB_TEST_POSTGIS_DSN into an error instead of skips."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def collect(**env):
    """Collects one test module under the repository's conftest.py with the given environment."""
    environment = {k: v for k, v in os.environ.items() if k not in ("INFDB_REQUIRE_DB_TESTS", "INFDB_TEST_POSTGIS_DSN")}
    environment.update(env)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "tests/unit/test_models.py"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


class RequireDbTestsTest(unittest.TestCase):
    def test_missing_dsn_fails_when_required(self):
        result = collect(INFDB_REQUIRE_DB_TESTS="1")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("INFDB_TEST_POSTGIS_DSN is not set", result.stderr)

    def test_empty_dsn_fails_when_required(self):
        result = collect(INFDB_REQUIRE_DB_TESTS="1", INFDB_TEST_POSTGIS_DSN="")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)

    def test_dsn_set_when_required(self):
        result = collect(INFDB_REQUIRE_DB_TESTS="1", INFDB_TEST_POSTGIS_DSN="postgresql://ci@127.0.0.1/postgres")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_dsn_is_fine_locally(self):
        result = collect()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
