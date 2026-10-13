"""Offline regression tests for generated feature-provider configuration."""

import ast
import logging
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import MagicMock

import yaml

SERVICE = Path(__file__).resolve().parents[1]
ROOT = SERVICE.parents[2]
GENERATOR = SERVICE / "workspaces/pygeowatch/watch_and_generate_pygeoapi_config.py"
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"


class TimeseriesConfigTest(unittest.TestCase):
    def generate(self, time_type, target_epsg=4326):
        # Execute the actual builder, isolating module-level InfDB/DB setup.
        tree = ast.parse(GENERATOR.read_text(encoding="utf-8"))
        builder = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "build_config_on_conn"
        )
        builder.returns = None
        for argument in builder.args.args:
            argument.annotation = None
        columns = [("id", "text"), ("ts_metadata_id", "int4"), ("value", "float8"), ("geom", "geometry")]
        if time_type is not None:
            columns.append(("time", time_type))
        sources = [
            {"schema": "opendata", "table": table, "geom_col": "geom", "srid": 4326}
            for table in ("openmeteo_observations", "openmeteo_values")
        ]
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        transform = MagicMock(side_effect=lambda **kwargs: f"{kwargs['table']}__{kwargs['target_epsg']}")

        def write_yaml(data, path):
            Path(path).write_text(yaml.safe_dump(data), encoding="utf-8")

        with tempfile.TemporaryDirectory(prefix="infdb-167-") as temp_dir:
            output = Path(temp_dir) / "pygeoapi-config.yml"
            namespace = {
                "log": logging.getLogger(__name__),
                "defaultdict": defaultdict,
                "list_geometry_sources": lambda _: sources,
                "pick_id_column": lambda *args: "id",
                "resolve_srid": lambda *args, **kwargs: 4326,
                "list_columns": lambda *args: columns,
                "ensure_target_view": transform,
                "make_epsg_uri": lambda epsg: f"http://www.opengis.net/def/crs/EPSG/0/{epsg}",
                "atomic_write_yaml": write_yaml,
                "OUTPUT_CONFIG_PATH": output,
                "TARGET_EPSG": target_epsg,
                "CRS84_URI": CRS84,
                "GERMANY_BBOX_CRS84": [5.866315, 47.270111, 15.041932, 55.058384],
                "FORCE_CRS84_ONLY": False,
                "FORCE_DB_TRANSFORM_ALL": True,
                "_FORCE_SET": set(),
                "_EXCLUDES": set(),
                "POSTGRES_HOST": "infdb-db",
                "POSTGRES_PORT": 5432,
                "POSTGRES_DB": "infdb",
                "POSTGRES_USER": "infdb",
                "POSTGRES_PASSWORD": "test-only",
                "PYGEOAPI_PORT": 5000,
                "PYGEOAPI_HOST": "http://localhost:5000",
            }
            exec(compile(ast.Module(body=[builder], type_ignores=[]), str(GENERATOR), "exec"), namespace)
            namespace["build_config_on_conn"](connection)
            config = yaml.safe_load(output.read_text(encoding="utf-8"))
        self.assertEqual(set(config), {"server", "logging", "metadata", "resources"})
        self.assertEqual(set(config["resources"]), {"openmeteo_observations", "openmeteo_values"})
        return config["resources"], transform, cursor

    def test_timestamp_enables_datetime_on_point_and_relational_views(self):
        for time_type in ("timestamp", "timestamptz"):
            with self.subTest(time_type=time_type):
                resources, transform, _ = self.generate(time_type)
                transform.assert_not_called()
                for name, resource in resources.items():
                    provider = resource["providers"][0]
                    self.assertEqual(resource["type"], "collection")
                    self.assertEqual(provider["name"], "PostgreSQL")
                    self.assertEqual(provider["type"], "feature")
                    self.assertEqual(provider.get("time_field"), "time")
                    self.assertEqual(provider["id_field"], "id")
                    self.assertEqual(provider["table"], name)
                    self.assertIn("time", provider["properties"])
                    self.assertNotIn("geom", provider["properties"])
                    self.assertEqual(provider["data"]["search_path"], ["opendata"])

    def test_time_field_survives_crs_helper_view(self):
        resources, transform, cursor = self.generate("timestamptz", target_epsg=25832)
        self.assertEqual(transform.call_count, 2)
        self.assertIs(transform.call_args.kwargs["cursor"], cursor)
        self.assertIn("time", transform.call_args.kwargs["non_geom_properties"])
        for name, resource in resources.items():
            provider = resource["providers"][0]
            self.assertEqual(provider["table"], f"{name}__25832")
            self.assertEqual(provider.get("time_field"), "time")
            self.assertTrue(provider["storage_crs"].endswith("/25832"))

    def test_missing_or_text_time_does_not_enable_datetime(self):
        for time_type in (None, "text"):
            with self.subTest(time_type=time_type):
                resources, _, _ = self.generate(time_type)
                for resource in resources.values():
                    self.assertNotIn("time_field", resource["providers"][0])

    def test_service_and_documented_collection_yaml_structure(self):
        compose = yaml.safe_load((SERVICE / "compose.yml").read_text(encoding="utf-8"))
        self.assertIn("pygeoapi", compose["services"])
        self.assertIn("pygeowatch", compose["services"])
        config = yaml.safe_load(
            (SERVICE / "workspaces/pygeowatch/config-infdb-pygeoapi.yml").read_text(encoding="utf-8")
        )
        self.assertIsInstance(config["logging"], dict)
        docs = (ROOT / "docs/mkdocs/docs/usage/services/pygeoapi.md").read_text(encoding="utf-8")
        example = yaml.safe_load(docs.split("```yaml\n", 1)[1].split("```", 1)[0])
        collection = example["resources"]["openmeteo_observations"]
        provider = collection["providers"][0]
        self.assertEqual(collection["type"], "collection")
        self.assertEqual(len(collection["extents"]["spatial"]["bbox"]), 4)
        self.assertEqual(provider.get("time_field"), "time")
        self.assertIsInstance(provider["data"]["port"], int)


if __name__ == "__main__":
    unittest.main()
