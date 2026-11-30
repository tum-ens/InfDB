"""Exit codes of the tool runners tools/tools.py and tools/tools.sh."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS_PY = ROOT / "tools" / "tools.py"
TOOLS_SH = ROOT / "tools" / "tools.sh"

STUB_DOTENV = """
def load_dotenv(*args, **kwargs):
    return False
"""

STUB_PYINFDB = """
import logging
import sys


class _DB:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute_query(self, *args, **kwargs):
        return []


class InfDB:
    def __init__(self, *args, **kwargs):
        pass

    def get_logger(self):
        logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s", force=True)
        return logging.getLogger("tools")

    def connect(self):
        return _DB()
"""

# Stands in for `bash tools.sh ...`: announces itself, then runs until the runner stops it.
FAKE_BASH = """#!/bin/sh
echo started
exec sleep 30
"""


class ToolsPyInterruptTest(unittest.TestCase):
    def test_ctrl_c_exits_with_130(self):
        """A cancelled run must not look successful to callers such as CI or shell scripts (#181)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "dotenv.py").write_text(STUB_DOTENV)
            (tmp / "pyinfdb.py").write_text(STUB_PYINFDB)
            fake_bash = tmp / "bin" / "bash"
            fake_bash.parent.mkdir()
            fake_bash.write_text(FAKE_BASH)
            fake_bash.chmod(0o755)
            env = {"PATH": f"{fake_bash.parent}{os.pathsep}/usr/bin{os.pathsep}/bin", "PYTHONPATH": str(tmp)}

            process = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(TOOLS_PY),
                    "-t",
                    "ro-heat",
                    "-a",
                    "09780139",
                    "-n",
                    "1",
                    "--db-host",
                    "localhost",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                output = []
                for line in process.stdout:
                    output.append(line)
                    if "[09780139] started" in line:
                        break
                else:
                    self.fail("tools.py never started the tool run:\n" + "".join(output))
                process.send_signal(signal.SIGINT)
                remaining, _ = process.communicate(timeout=20)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            self.assertIn("Operation cancelled by user", remaining)
            self.assertEqual(process.returncode, 130, "".join(output) + remaining)


# Records each docker call, one argument per line, and fails `up` with FAKE_UP_EXIT.
FAKE_DOCKER = """#!/bin/sh
for arg in "$@"; do echo "$arg"; done >> "$DOCKER_LOG"
echo "--" >> "$DOCKER_LOG"
for arg in "$@"; do [ "$arg" = up ] && exit "${FAKE_UP_EXIT:-0}"; done
exit 0
"""


@unittest.skipUnless(shutil.which("bash"), "bash not available")
class ToolsShTest(unittest.TestCase):
    """tools.sh takes exactly (-p PROFILE | -t TOOL) AGS, as tools.py and the docs call it."""

    def run_tools_sh(self, *args, up_exit=0):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # A copy outside the repository keeps the real .env and tools.env out of the test.
            (tmp / "tools").mkdir()
            script = tmp / "tools" / "tools.sh"
            shutil.copy(TOOLS_SH, script)
            fake_docker = tmp / "bin" / "docker"
            fake_docker.parent.mkdir()
            fake_docker.write_text(FAKE_DOCKER)
            fake_docker.chmod(0o755)
            log = tmp / "docker.log"
            log.touch()
            env = {
                "PATH": f"{fake_docker.parent}{os.pathsep}/usr/bin{os.pathsep}/bin",
                "DOCKER_LOG": str(log),
                "FAKE_UP_EXIT": str(up_exit),
            }
            result = subprocess.run(
                [shutil.which("bash"), str(script), *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            calls = [call.split("\n") for call in log.read_text().split("\n--\n") if call]
            return result, calls

    def test_usage_names_the_ags_argument(self):
        for args in ((), ("-t", "ro-heat"), ("-t", "ro-heat", "09780139", "--build")):
            with self.subTest(args=args):
                result, calls = self.run_tools_sh(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn("(-p <profile> | -t <tool>) <ags>", result.stdout)
                self.assertEqual(calls, [])

    def test_unknown_mode_shows_usage(self):
        result, calls = self.run_tools_sh("-x", "ro-heat", "09780139")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Usage:", result.stdout)
        self.assertEqual(calls, [])

    def test_tool_run_passes_only_the_tool_name_and_its_exit_code(self):
        for up_exit in (0, 3):
            with self.subTest(up_exit=up_exit):
                result, calls = self.run_tools_sh("-t", "ro-heat", "09780139", up_exit=up_exit)
                self.assertEqual(result.returncode, up_exit, result.stdout + result.stderr)
                up, down = calls
                self.assertEqual(up[up.index("-p") + 1], "infdb_09780139")
                self.assertEqual(
                    up[up.index("up") :],
                    ["up", "--no-deps", "--remove-orphans", "--exit-code-from", "ro-heat", "ro-heat"],
                )
                self.assertIn("down", down)

    def test_profile_run_passes_its_exit_code(self):
        result, calls = self.run_tools_sh("-p", "linear", "09780139", up_exit=4)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        up, _down = calls
        self.assertEqual(up[up.index("--profile") + 1], "linear")


if __name__ == "__main__":
    unittest.main()
