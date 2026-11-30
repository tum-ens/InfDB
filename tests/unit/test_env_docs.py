"""The documented .env values match .env.template, except values the docs ask users to change."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/mkdocs/docs/usage/setup/environment-variables.md"
ASSIGNMENT = re.compile(r"^\s*([A-Z][A-Z0-9_]+)=([^\s#]*)", re.MULTILINE)
# Secrets the docs replace with placeholders, and settings they show as examples.
EXAMPLES = re.compile(r"PASSWORD|TOKEN|SECRET|EMAIL|^COMPOSE_PROFILES$|^SERVICES_BIND_IP$")


def assignments(text):
    return ASSIGNMENT.findall(text)


class EnvDocsTest(unittest.TestCase):
    def test_documented_values_match_the_template(self):
        template = dict(assignments((ROOT / ".env.template").read_text()))
        for key, value in assignments(DOC.read_text()):
            with self.subTest(key=key):
                self.assertIn(key, template, f"{key} is documented but not in .env.template")
                if not EXAMPLES.search(key):
                    self.assertEqual(value, template[key], f"{key} differs from .env.template")


if __name__ == "__main__":
    unittest.main()
