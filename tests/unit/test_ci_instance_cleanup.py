"""Ensure disposable instance cleanup reloads its own environment."""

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
            fake_bin = work / "bin"
            fake_bin.mkdir()
            docker = fake_bin / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$BASE_NAME" >> "$CI_CLEANUP_TRACE"\n')
            docker.chmod(0o700)
            for name in ("a", "b"):
                instance = work / name
                instance.mkdir()
                (instance / ".env").write_text(f"BASE_NAME=ci-fixture-{name}\n")
                (instance / "infdb.sh").write_text(
                    "#!/bin/bash\nset -euo pipefail\n"
                    "set -a; source .env; set +a\n"
                    '[ "$1" = remove ] && [ "$2" = db ]\n'
                    'printf "%s\\n" "$BASE_NAME" >> "$CI_CLEANUP_TRACE"\n'
                )
            result = subprocess.run(
                ["/bin/bash", "-c", 'source "$CI_HELPERS"; remove_instances a b'],
                env={
                    **os.environ,
                    "WORK": str(work),
                    "CI_HELPERS": str(ROOT / "tests/ci/lib_instances.sh"),
                    "CI_CLEANUP_TRACE": str(trace),
                    "BASE_NAME": "production-do-not-touch",
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(trace.read_text().splitlines(), ["ci-fixture-a", "ci-fixture-b"])
