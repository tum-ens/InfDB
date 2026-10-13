"""Address comparison keys, tested without importing DB/geospatial dependencies."""

import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[2] / "src/infdb_package/pyinfdb/address.py"
spec = importlib.util.spec_from_file_location("address", MODULE_PATH)
if spec is None or spec.loader is None:
    raise ImportError("Repository test module could not be loaded")
address = importlib.util.module_from_spec(spec)
spec.loader.exec_module(address)


class AddressNormalizationTest(unittest.TestCase):
    def test_german_characters_and_unicode_composition(self):
        for value in ("Müllerstraße", "MUELLERSTRASSE", "Mu\u0308llerstraße", "MÜLLERSTRAẞE"):
            with self.subTest(value=value):
                self.assertEqual(address.normalize_street_name(value), "muellerstrasse")
        self.assertEqual(address.normalize_street_name("Ölberg-Überweg"), "oelberg ueberweg")

    def test_terminal_street_abbreviations(self):
        for value in ("Hauptstr.", "Haupt Str.", "Haupt-Straße", "Hauptstrasse", "Haupt Straße", "Haupt Str"):
            with self.subTest(value=value):
                self.assertEqual(address.normalize_street_name(value), "hauptstrasse")

    def test_whitespace_and_hyphens(self):
        for dash in "-‐‑‒–—−":
            with self.subTest(dash=dash):
                value = f" \tKonrad {dash} Adenauer\u00a0{dash} Str.\n"
                self.assertEqual(address.normalize_street_name(value), "konrad adenauerstrasse")

    def test_street_content_is_preserved(self):
        for value, expected in (
            ("Straße des 17. Juni", "strasse des 17. juni"),
            ("Straße 12", "strasse 12"),
            ("Hauptstr. 12a", "hauptstr. 12a"),
            ("Stralsunder Weg", "stralsunder weg"),
            ("Am Straßenbahnhof", "am strassenbahnhof"),
            ("Dr. Meier Weg", "dr. meier weg"),
            ("A/B; C", "a/b; c"),
        ):
            with self.subTest(value=value):
                self.assertEqual(address.normalize_street_name(value), expected)

    def test_house_number_suffixes_ranges_and_slashes(self):
        for value, expected in (
            (" 12 A ", "12a"),
            ("12a", "12a"),
            ("12 A – 14 B", "12a-14b"),
            ("12 - 14", "12-14"),
            ("12 a - c", "12a-c"),
            ("12 / 1", "12/1"),
            ("0012 A", "0012a"),
            ("12 AB", "12 ab"),
            ("12; 14", "12; 14"),
            ("12, 14", "12, 14"),
        ):
            with self.subTest(value=value):
                self.assertEqual(address.normalize_house_number(value), expected)
        for dash in "-‐‑‒–—−":
            with self.subTest(dash=dash):
                self.assertEqual(address.normalize_house_number(f"12 {dash} 14"), "12-14")

    def test_distinct_house_numbers_do_not_collapse(self):
        values = ("12", "12 A", "12 B", "12 - 14", "12 / 14", "0012", "14 - 12", "12 A - 14 B")
        keys = {address.normalize_house_number(value) for value in values}
        self.assertEqual(len(keys), len(values))

    def test_distinct_street_names_do_not_collapse(self):
        values = ("Hauptstraße", "Hauptweg", "Hauptplatz", "Straße 12", "Straße 14", "AB Weg", "A-B Weg")
        keys = {address.normalize_street_name(value) for value in values}
        self.assertEqual(len(keys), len(values))

    def test_missing_values_and_wrong_types(self):
        for normalize in (address.normalize_street_name, address.normalize_house_number):
            for value in (None, "", " \t\n\u00a0"):
                with self.subTest(function=normalize.__name__, value=value):
                    self.assertIsNone(normalize(value))
            for value in (12, [], float("nan")):
                with self.subTest(function=normalize.__name__, value=value):
                    with self.assertRaises(TypeError):
                        normalize(value)
        self.assertIsNone(address.normalize_street_name(" -- "))

    def test_idempotence(self):
        for normalize, values in (
            (address.normalize_street_name, ("MÜLLER-Str.", " Haupt Straße ", "Straße des 17. Juni", "--", None)),
            (address.normalize_house_number, ("12 A – 14 B", "12 / 1", "0012", None)),
        ):
            for value in values:
                with self.subTest(function=normalize.__name__, value=value):
                    key = normalize(value)
                    self.assertEqual(normalize(key), key)


if __name__ == "__main__":
    unittest.main()
