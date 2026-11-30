"""The package is called pyinfdb; manifests, imports and the API docs script must not use the old name infdb."""

import importlib.util
import re
import subprocess
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Optional leading quote: notebooks store each source line as a JSON string.
OLD_IMPORT = re.compile(r'^\s*"?(?:from infdb(?:\.\w+)* import|import infdb\b)', re.MULTILINE)


def tracked(*patterns):
    output = subprocess.run(["git", "ls-files", "-z", "--", *patterns], cwd=ROOT, check=True, capture_output=True)
    return [ROOT / name for name in output.stdout.decode().split("\0") if name]


class PyinfdbNameTest(unittest.TestCase):
    def test_path_sources_of_the_package_are_named_pyinfdb(self):
        wrong = []
        for manifest in tracked("pyproject.toml", "*/pyproject.toml"):
            sources = tomllib.loads(manifest.read_text()).get("tool", {}).get("uv", {}).get("sources", {})
            for name, source in sources.items():
                if isinstance(source, dict) and str(source.get("path", "")).rstrip("/").endswith("infdb_package"):
                    if name != "pyinfdb":
                        wrong.append(f"{manifest.relative_to(ROOT)}: {name}")
        self.assertEqual(wrong, [])

    def test_no_import_of_the_old_package_name(self):
        wrong = [
            str(path.relative_to(ROOT))
            for path in tracked("*.py", "*.ipynb")
            if path.is_file() and OLD_IMPORT.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(wrong, [])

    def test_api_docs_script_finds_the_package(self):
        script = ROOT / "src/infdb_package/scripts/gen_api_docs.py"
        spec = importlib.util.spec_from_file_location("gen_api_docs", script)
        if spec is None or spec.loader is None:
            raise RuntimeError("Missing gen_api_docs")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(module.PKG_DIR.is_dir(), module.PKG_DIR)


if __name__ == "__main__":
    unittest.main()
