"""Ensure cleanup reloads instance settings and removes every owned container."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class InstanceCleanupTest(unittest.TestCase):
    def test_cleanup_targets_each_instance_even_with_inherited_project_name(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            trace = work / "cleanup.txt"
            removals = work / "removals.txt"
            fake_bin = work / "bin"
            fake_bin.mkdir()
            docker = fake_bin / "docker"
            docker.write_text("""#!/bin/bash
case "$1" in
  compose) echo "$BASE_NAME" >> "$CI_CLEANUP_TRACE" ;;
  ps) case "$*" in
    *"project=ci-fixture-a"*) echo owned-a ;;
    *"project=ci-fixture-b"*) echo owned-b ;;
    *) exit 2 ;;
    esac ;;
  rm) echo "$*" >> "$CI_CLEANUP_REMOVALS" ;;
  *) exit 2 ;;
esac
""")
            docker.chmod(0o700)
            for name in ("a", "b"):
                instance = work / name
                instance.mkdir()
                (instance / ".env").write_text(f"BASE_NAME=ci-fixture-{name}\n")
                (instance / "infdb.sh").write_text("""#!/bin/bash
set -euo pipefail
set -a; source .env; set +a
[ "$1" = remove ] && [ "$2" = db ]
echo "$BASE_NAME" >> "$CI_CLEANUP_TRACE"
""")
            result = subprocess.run(
                ["/bin/bash", "-c", 'source "$CI_HELPERS"; remove_instances a b'],
                env={
                    **os.environ,
                    "WORK": str(work),
                    "RUN_ID": "fixture",
                    "CI_HELPERS": str(ROOT / "tests/ci/lib_instances.sh"),
                    "CI_CLEANUP_TRACE": str(trace),
                    "CI_CLEANUP_REMOVALS": str(removals),
                    "BASE_NAME": "production-do-not-touch",
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(trace.read_text().splitlines(), ["ci-fixture-a", "ci-fixture-b"])
            self.assertEqual(removals.read_text().splitlines(), ["rm -f owned-a", "rm -f owned-b"])
