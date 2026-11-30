"""sunpot-core gets its XML configuration as a file and reports its own exit status (#19)."""

import shlex
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET  # nosec B405
from pathlib import Path

import yaml

SUNPOT_DIR = Path(__file__).resolve().parents[2] / "tools" / "sunpot"


class SunpotComposeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = yaml.safe_load((SUNPOT_DIR / "docker-compose.yml").read_text())["services"]["sunpot-core"]

    def config_mount(self):
        (mount,) = [m for m in self.core["volumes"] if isinstance(m, dict) and m["target"] == "/sunpotConfig.xml"]
        return mount

    def test_mounted_configuration_is_a_parseable_file(self):
        config_path = SUNPOT_DIR / self.config_mount()["source"]
        self.assertTrue(config_path.is_file(), f"Missing configuration file: {config_path}")
        root = ET.parse(config_path).getroot()  # nosec B314
        self.assertEqual(root.tag, "{http://sunpot.de/}SunPotConfig")

    def test_missing_source_is_not_created_as_a_directory(self):
        mount = self.config_mount()
        self.assertEqual(mount["type"], "bind")
        self.assertTrue(mount["read_only"])
        self.assertIs(mount["bind"]["create_host_path"], False)

    def test_shell_passes_on_the_core_exit_status(self):
        self.assertEqual(self.core["entrypoint"], "/bin/sh")
        flag, command = self.core["command"]
        self.assertEqual(flag, "-c")
        self.assertIn("/sunpot/bin/sunpot-core", command)
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "core.sh"
            for status in (0, 17):
                with self.subTest(status=status):
                    stub.write_text(f"exit {status}\n")
                    simulated = command.replace("/sunpot/bin/sunpot-core", f"/bin/sh {shlex.quote(str(stub))}")
                    result = subprocess.run(["/bin/sh", "-c", simulated], capture_output=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, status, result.stderr.decode())


if __name__ == "__main__":
    unittest.main()
