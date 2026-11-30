"""Exit codes of the tool runners tools/tools.py and tools/tools.sh."""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS_PY = ROOT / "tools" / "tools.py"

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


if __name__ == "__main__":
    unittest.main()
