"""Check column guards without importing optional scientific dependencies."""

import __future__

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[2] / "tools/ro-heat/src/refurbishment.py"
FUNCTIONS = ("simulate_refurbishment", "harmonize_with_quota")


def load_functions(optimize):
    # Execute only checked-in repository definitions, never external input; empty parameters avoid numeric work.
    tree = ast.parse(SOURCE.read_text())
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS]
    namespace = {}
    exec(compile(tree, str(SOURCE), "exec", flags=__future__.annotations.compiler_flag, optimize=optimize), namespace)  # nosec B102
    return namespace


class RefurbishmentColumnValidationTest(unittest.TestCase):
    def test_missing_column_raises_even_with_optimization(self):
        for optimize in (0, 1, 2):
            functions = load_functions(optimize)
            for name in FUNCTIONS:
                with self.subTest(optimize=optimize, function=name):
                    args = (
                        (SimpleNamespace(columns=["age"]), 2030, {}, None)
                        if name == FUNCTIONS[0]
                        else (SimpleNamespace(columns=["age"]), {}, None, None)
                    )
                    with self.assertRaisesRegex(AssertionError, "Column 'custom_age' not in DataFrame"):
                        functions[name](*args, age_column="custom_age")

    def test_existing_custom_column_preserves_returned_frame(self):
        frame = SimpleNamespace(columns=["custom_age"])
        for optimize in (0, 1, 2):
            functions = load_functions(optimize)
            for name in FUNCTIONS:
                with self.subTest(optimize=optimize, function=name):
                    args = (frame, 2030, {}, None) if name == FUNCTIONS[0] else (frame, {}, None, None)
                    self.assertIs(functions[name](*args, age_column="custom_age"), frame)


if __name__ == "__main__":
    unittest.main()
