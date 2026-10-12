"""Verify that the CI Bandit command discovers LOW findings in nested code."""
import os
import shutil
import subprocess  # nosec B404 - Executes the checked-in CI scanner command against temporary fixtures.
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("bandit"), "Bandit CLI is required for the CI scope regression")
class BanditScopeTest(unittest.TestCase):
    def test_nested_low_finding_is_reported(self):
        command = next(line.strip().removeprefix("- ") for line in (ROOT / ".gitlab-ci.yml").read_text().splitlines()
                       if line.strip().startswith("- bandit "))
        with tempfile.TemporaryDirectory(prefix="infdb73-ci-", dir="/private/tmp") as tmp:
            target = Path(tmp)
            for name in ("src/__init__.py", "tests/conftest.py", "tools/tools.py"):
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("")
            for name in ("services/infdb-import/src/new_low.py", "tools/buildings-to-street/src/building_low.py"):
                low = target / name
                low.parent.mkdir(parents=True)
                low.write_text("assert True\n")
            ignored = target / "build/build_ignored.py"
            ignored.parent.mkdir()
            ignored.write_text("assert True\n")
            result = subprocess.run(  # nosec B603 - Repository-controlled CI command; fixture paths contain no external input.
                ["/bin/bash", "--noprofile", "--norc", "-c", command], cwd=target,
                env=os.environ.copy(), text=True, capture_output=True, check=False,
            )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("new_low.py", result.stdout)
        self.assertIn("building_low.py", result.stdout)
        self.assertNotIn("build_ignored.py", result.stdout)
        self.assertIn("[B101:", result.stdout)


if __name__ == "__main__":
    unittest.main()
