"""Check the Sunpot configuration mount and core failure propagation offline."""

import shlex
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml


SUNPOT_DIR = Path(__file__).resolve().parents[1]


class SunpotComposeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = yaml.safe_load((SUNPOT_DIR / "docker-compose.yml").read_text())["services"]["sunpot-core"]

    def test_mounted_configuration_is_a_parseable_file(self):
        mount = self.core["volumes"][0]
        if isinstance(mount, str):
            source, target = mount.split(":", 1)
        else:
            source, target = mount["source"], mount["target"]
        self.assertEqual(target, "/sunpotConfig.xml")
        config_path = SUNPOT_DIR / source
        self.assertTrue(config_path.is_file(), f"Missing configuration file: {config_path}")
        self.assertGreater(config_path.stat().st_size, 0)
        self.assertEqual(ET.parse(config_path).getroot().tag, "{http://sunpot.de/}SunPotConfig")

    def test_missing_source_cannot_be_created_as_a_directory(self):
        mount = self.core["volumes"][0]
        self.assertIsInstance(mount, dict, "A bind mount must disable automatic source creation")
        self.assertEqual(mount["type"], "bind")
        self.assertTrue(mount["read_only"])
        self.assertIs(mount["bind"]["create_host_path"], False)

    def test_shell_preserves_core_exit_status(self):
        self.assertEqual(self.core["entrypoint"], "/bin/sh")
        self.assertEqual(self.core["command"][0], "-c")
        command = self.core["command"][1]
        self.assertIn("/sunpot/bin/sunpot-core", command)
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            stub = Path(tmp) / "core.sh"
            for status in (0, 17):
                with self.subTest(status=status):
                    stub.write_text(f"exit {status}\n")
                    simulated = command.replace("/sunpot/bin/sunpot-core", f"/bin/sh {shlex.quote(str(stub))}")
                    result = subprocess.run(
                        ["/bin/sh", "-c", simulated],
                        env={
                            key: "test"
                            for key in ("CITYDBV4_HOST", "CITYDBV4_DB", "CITYDBV4_USER", "CITYDBV4_PASSWORD")
                        },
                        capture_output=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, status, result.stderr.decode())


if __name__ == "__main__":
    unittest.main()
