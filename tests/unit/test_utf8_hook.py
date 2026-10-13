"""Test the UTF-8 hook's pre-commit interface without installing system tools."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# pre-commit ships no type stubs or py.typed marker.
from pre_commit.all_languages import languages  # type: ignore[import-untyped]
from pre_commit.clientlib import load_config  # type: ignore[import-untyped]
from pre_commit.commands.run import Classifier  # type: ignore[import-untyped]
from pre_commit.repository import _non_cloned_repository_hooks  # type: ignore[import-untyped]
from pre_commit.store import Store  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]


class TestUtf8Hook(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="infdb-75-hook-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.previous_cwd = Path.cwd()
        self.addCleanup(os.chdir, self.previous_cwd)
        os.chdir(self.root)

        # A stand-in records argv and returns a controlled status. It does not
        # validate bytes: these tests cover pre-commit integration, not isutf8.
        executable = self.root / "bin" / "isutf8"
        executable.parent.mkdir()
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps(sys.argv[1:]))\n"
            "sys.exit(int(os.environ.get('UTF8_TEST_STATUS', '0')))\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
        (executable.parent / "python").symlink_to(sys.executable)
        environment = patch.dict(
            os.environ,
            {
                "PATH": f"{executable.parent}{os.pathsep}{os.environ['PATH']}",
                "UTF8_TEST_STATUS": "0",
                "PRE_COMMIT_NO_CONCURRENCY": "1",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

        # Also permit running these tests against the old hook as a negative
        # control, from the same temporary working directory.
        script = ROOT / "tests" / "ci" / "encoding_check.py"
        if script.exists():
            target = self.root / "tests" / "ci" / script.name
            target.parent.mkdir(parents=True)
            shutil.copyfile(script, target)

        config = load_config(str(ROOT / ".pre-commit-config.yaml"))
        local = next(repo for repo in config["repos"] if repo["repo"] == "local")
        self.hook = next(
            hook
            for hook in _non_cloned_repository_hooks(local, Store(str(self.root / "store")), config)
            if hook.id == "check-utf8"
        )

    def write_file(self, name, contents=b"# valid\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return name

    def run_hook(self, candidates):
        filenames = tuple(Classifier(candidates).filenames_for_hook(self.hook))
        return languages[self.hook.language].run_hook(
            self.hook.prefix,
            self.hook.entry,
            self.hook.args,
            filenames if self.hook.pass_filenames else (),
            is_local=True,
            require_serial=True,
            color=False,
        )

    def test_forwards_basenames_spaces_and_option_like_filenames(self):
        names = [self.write_file(name) for name in ("sample.py", "space ä.py", "--help.py")]
        status, output = self.run_hook(names)
        self.assertEqual(status, 0, output)
        arguments = json.loads(output)
        self.assertEqual(arguments[0], "--")
        self.assertCountEqual(arguments[1:], names)

    def test_propagates_validator_failure(self):
        name = self.write_file("sample.py")
        with patch.dict(os.environ, {"UTF8_TEST_STATUS": "7"}):
            status, output = self.run_hook([name])
        self.assertEqual(status, 7, output)

    def test_excludes_cache_and_venv_at_any_depth(self):
        names = [
            self.write_file(name)
            for name in (
                "sample.py",
                ".cache/a.py",
                ".venv/b.py",
                "nested/.cache/c.py",
                "nested/.venv/d.py",
                "nested/.cacheable/e.py",
            )
        ]
        self.assertCountEqual(
            Classifier(names).filenames_for_hook(self.hook),
            ["sample.py", "nested/.cacheable/e.py"],
        )

    def test_passes_binary_named_python_but_ignores_other_extensions(self):
        names = [self.write_file(name, b"\xff") for name in ("sample.py", "binary.png")]
        status, output = self.run_hook(names)
        self.assertEqual(status, 0, output)
        self.assertIn(b"sample.py", output)
        self.assertEqual(json.loads(output), ["--", "sample.py"])

    def test_python_fallback_checks_actual_selected_bytes(self):
        (self.root / "bin" / "isutf8").rename(self.root / "bin" / "validator-disabled")
        valid = self.write_file("valid.py")
        invalid = self.write_file("invalid.py", b"\xff")
        self.write_file("untracked.py", b"\xff")
        status, output = self.run_hook([valid])
        self.assertEqual(status, 0, output)
        status, output = self.run_hook([invalid])
        self.assertEqual(status, 1, output)
        self.assertIn(b"invalid.py", output)
        self.assertNotIn(b"untracked.py", output)

    def test_does_not_scan_unselected_files(self):
        name = self.write_file("sample.py")
        self.write_file("untracked.py", b"\xff")
        status, output = self.run_hook([name])
        self.assertEqual(status, 0, output)
        self.assertEqual(json.loads(output), ["--", name])


if __name__ == "__main__":
    unittest.main()
