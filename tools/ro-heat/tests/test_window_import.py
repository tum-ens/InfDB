"""Only an absent top-level EnTiSe package may skip generator tests."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class WindowImportTest(unittest.TestCase):
    def import_integration(self, files=None):
        tests = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, content in (files or {}).items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            script = """
import importlib.util
import runpy
import sys
from unittest.mock import patch

sys.path[:0] = [sys.argv[1], sys.argv[2]]
integration = sys.argv[2] + "/test_window_integration.py"
missing = sys.argv[3] == "missing"
find_spec = importlib.util.find_spec
def optional_spec(name, *args, **kwargs):
    return None if missing and name == "entise" else find_spec(name, *args, **kwargs)
with patch.object(importlib.util, "find_spec", optional_spec):
    module = runpy.run_path(integration)
assert (module["RealGenerator"] is None) == missing
assert getattr(module["EnTiSeWindowTest"], "__unittest_skip__", False) == missing
assert getattr(module["WindowMainTest"].test_actual_main_payload_runs_in_real_entise,
               "__unittest_skip__", False) == missing
"""
            env = os.environ.copy()
            for name in (
                "OMP_NUM_THREADS",
                "OPENBLAS_NUM_THREADS",
                "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS",
                "NUMBA_NUM_THREADS",
            ):
                env[name] = "1"
            return subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    str(root),
                    str(tests),
                    "missing" if files is None else "installed",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )

    def test_missing_top_level_package_skips_real_generator_tests(self):
        result = self.import_integration()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_available_generator_keeps_real_generator_tests_enabled(self):
        result = self.import_integration(
            {
                "entise/__init__.py": "",
                "entise/core/__init__.py": "",
                "entise/core/generator.py": "class Generator: pass\n",
            }
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_broken_installed_package_fails_import(self):
        cases = [
            (
                {"entise/__init__.py": "import dependency_missing_inside_installed_entise\n"},
                "ModuleNotFoundError: No module named 'dependency_missing_inside_installed_entise'",
            ),
            (
                {"entise/__init__.py": "raise ImportError('broken EnTiSe installation')\n"},
                "ImportError: broken EnTiSe installation",
            ),
            ({"entise/__init__.py": ""}, "ModuleNotFoundError: No module named 'entise.core'"),
            (
                {"entise/__init__.py": "", "entise/core/__init__.py": "", "entise/core/generator.py": ""},
                "ImportError: cannot import name 'Generator'",
            ),
        ]
        for files, error in cases:
            with self.subTest(error=error):
                result = self.import_integration(files)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn(error, result.stderr)


if __name__ == "__main__":
    unittest.main()
