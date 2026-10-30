"""The LoD2 well-formedness check accepts valid GML, rejects broken files and never resolves external entities."""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pyinfdb

SOURCE = Path(__file__).resolve().parents[2] / "services/infdb-import/src"


def load_lod2():
    package = ModuleType("lod2_fixture")
    package.__path__ = [str(SOURCE)]
    dependencies = {
        "lod2_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": pyinfdb,
    }
    with patch.dict(sys.modules, dependencies):
        for name in ("utils", "lod2"):
            spec = importlib.util.spec_from_file_location(package.__name__ + "." + name, SOURCE / (name + ".py"))
            if spec is None or spec.loader is None:
                raise RuntimeError("Missing fixture loader")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
    return module


class Lod2XmlCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lod2 = load_lod2()

    def write(self, directory, name, text):
        path = Path(directory) / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_well_formed_gml_is_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory, "tile.gml", '<?xml version="1.0"?><CityModel><member/></CityModel>')
            self.assertTrue(self.lod2._is_valid_xml(path))

    def test_truncated_gml_is_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write(directory, "tile.gml", '<?xml version="1.0"?><CityModel><member>')
            self.assertFalse(self.lod2._is_valid_xml(path))

    def test_missing_file_is_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(self.lod2._is_valid_xml(str(Path(directory) / "missing.gml")))

    def test_external_entity_is_not_resolved(self):
        # A resolving parser would try to open the missing file and fail; a safe parser skips the entity.
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.txt"
            path = self.write(
                directory,
                "tile.gml",
                f'<?xml version="1.0"?><!DOCTYPE m [<!ENTITY x SYSTEM "{missing.as_uri()}">]><m>&x;</m>',
            )
            self.assertTrue(self.lod2._is_valid_xml(path))


if __name__ == "__main__":
    unittest.main()
