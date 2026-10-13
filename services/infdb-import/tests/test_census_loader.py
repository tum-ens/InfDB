"""Test worker orchestration without downloads, COPY, or a database server."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SOURCE = Path(__file__).resolve().parents[1] / "src"


class CensusLoaderTest(unittest.TestCase):
    def setUp(self):
        self.infdb = MagicMock()
        self.utils = MagicMock()
        self.views = MagicMock()
        self.tables = MagicMock()
        self.tables.RESOLUTIONS = ("100m", "1km", "10km")
        self.tables._table.side_effect = lambda schema, name: f'"{schema}"."{name}"'
        package = types.ModuleType("test_loader_package")
        package.__path__ = []
        pyinfdb = types.ModuleType("pyinfdb")
        pyinfdb.InfDB = MagicMock(return_value=self.infdb)
        spec = importlib.util.spec_from_file_location("test_loader_package.census2022", SOURCE / "census2022_2011.py")
        self.loader = importlib.util.module_from_spec(spec)
        with patch.dict(
            sys.modules,
            {
                "test_loader_package": package,
                "pyinfdb": pyinfdb,
                "test_loader_package.utils": self.utils,
                "test_loader_package.census_tables": self.tables,
                "test_loader_package.census_views": self.views,
            },
        ):
            spec.loader.exec_module(self.loader)
        self.infdb.get_config_value.side_effect = lambda keys: {
            "years": [2022, 2011],
            "resolutions": ["100m", "1km", "10km"],
            "prefix": "zensus",
            "schema": "opendata",
        }[keys[-1]]
        self.infdb.get_config_path.return_value = "/private/tmp/census-test-unused"
        self.infdb.get_db_parameters_dict.return_value = {"epsg": 25832}
        self.utils.download_files.return_value = ["/private/tmp/census-test-unused.zip"]
        self.utils.get_file.side_effect = ["100m.csv", "1km.csv", "10km.csv"]
        self.dataset = {
            "name": "Population",
            "status": "active",
            "year": 2022,
            "table_name": "bevoelkerungszahl",
            "url": "unused",
            "types": {"einwohner": "bigint"},
        }

    def test_worker_publishes_all_resolutions_once_after_copy(self):
        events = []
        self.utils.fast_copy_points_csv.side_effect = lambda *args, **kwargs: events.append("copy")
        self.tables.publish_category.side_effect = lambda *args: events.append("publish")
        self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.assertEqual(events, ["copy", "copy", "copy", "publish"])
        arguments = self.tables.publish_category.call_args.args
        self.assertEqual(arguments[1:5], ("opendata", "zensus", 2022, "bevoelkerungszahl"))
        loaded = arguments[5]
        self.assertEqual(set(loaded), {"100m", "1km", "10km"})
        self.assertEqual(len(set(loaded.values())), 3)
        for call in self.utils.fast_copy_points_csv.call_args_list:
            self.assertTrue(call.kwargs["table_name"].startswith("census_load_"))
            self.assertFalse(call.kwargs["create_spatial_index"])
            self.assertTrue(call.kwargs["clip_to_scope"])
            self.assertEqual(call.kwargs["column_types"], {"einwohner": "bigint"})
        self.assertEqual(self.infdb.connect.return_value.__enter__.return_value.execute_query.call_count, 3)

    def test_failed_copy_never_publishes_and_cleans_private_tables(self):
        self.utils.fast_copy_points_csv.side_effect = [None, RuntimeError("COPY failed")]
        self.assertFalse(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.tables.publish_category.assert_not_called()
        cleanup = self.infdb.connect.return_value.__enter__.return_value.execute_query.call_args_list
        self.assertEqual(len(cleanup), 2)
        self.assertTrue(all(call.args[0].startswith("DROP TABLE IF EXISTS") for call in cleanup))
        self.assertTrue(all("RESTRICT" in call.args[0] and "CASCADE" not in call.args[0] for call in cleanup))

    def test_missing_csv_fails_without_publishing_partial_resolutions(self):
        self.utils.get_file.side_effect = ["100m.csv", None, "10km.csv"]
        self.assertFalse(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.tables.publish_category.assert_not_called()
        self.views.create_cell_view.assert_not_called()

    def test_non_2022_dataset_retains_existing_import_behavior(self):
        self.dataset["year"] = 2011
        self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.tables.publish_category.assert_not_called()
        names = [call.kwargs["table_name"] for call in self.utils.fast_copy_points_csv.call_args_list]
        self.assertEqual(names, [f"zensus_2011_{r}_bevoelkerungszahl" for r in ("100m", "1km", "10km")])

    def test_2011_building_categories_use_pivot_loader_without_2022_publication(self):
        self.dataset.update(year=2011, table_name="gebaeude_art")
        self.infdb.get_config_value.side_effect = lambda keys: {
            "years": [2011, 2022],
            "resolutions": ["100m"],
            "prefix": "zensus",
            "schema": "opendata",
        }[keys[-1]]
        self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.utils.fast_copy_points_csv.assert_not_called()
        self.utils.fast_copy_pivoted_grid_csv.assert_called_once()
        options = self.utils.fast_copy_pivoted_grid_csv.call_args.kwargs
        self.assertEqual(options["table_name"], "zensus_2011_100m_gebaeude_art")
        self.assertEqual(options["pivot_codes"]["sonstige_gebaeude_mit_wohnraum"], "12")
        self.tables.publish_category.assert_not_called()
        # The 2011 pivot has coordinates but no gitter_id column for the 2022 cell view.
        self.views.create_cell_view.assert_not_called()

    def test_2022_category_does_not_use_2011_pivot(self):
        self.dataset["table_name"] = "gebaeude_art"
        self.assertTrue(self.loader.process_dataset(self.dataset, "infdb-import"))
        self.utils.fast_copy_pivoted_grid_csv.assert_not_called()
        self.assertEqual(self.utils.fast_copy_points_csv.call_count, 3)
        self.tables.publish_category.assert_called_once()


if __name__ == "__main__":
    unittest.main()
