"""Road boundary regressions without Docker, downloads, or a database server."""

import importlib.util
import sqlite3
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import geopandas as gpd
from shapely import wkt
from shapely.geometry import LineString, box

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "services/infdb-import/src"
WAYS = ROOT / "tools/infdb-basedata-ways"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Only geometry/SQL logic is under test. Stub the unrelated download and InfDB
# entry-point dependencies so this suite needs geopandas and sqlalchemy only.
package = types.ModuleType("boundary_test_import")
package.__path__ = [str(SOURCE)]
with patch.dict(
    sys.modules,
    {
        "boundary_test_import": package,
        **{name: Mock() for name in ("pySmartDL", "chardet", "bs4", "requests", "psycopg2")},
    },
):
    utils = load_module("boundary_test_import.utils", SOURCE / "utils.py")
    osm = load_module("boundary_test_import.osm", SOURCE / "osm.py")
    basemap = load_module("boundary_test_import.basemap", SOURCE / "basemap.py")
    ways_package = types.ModuleType("src")
    ways_package.__path__ = [str(WAYS / "src")]
    with patch.dict(sys.modules, {"src": ways_package}):
        ways_main = load_module("boundary_test_ways", WAYS / "main.py")


class BoundaryClipTest(unittest.TestCase):
    def setUp(self):
        self.infdb = MagicMock()
        self.infdb.get_toolname.return_value = "infdb-import"
        self.infdb.get_config_value.return_value = None
        # Synthetic river-border mismatch, not a claim about Ulm's coordinates.
        self.boundary = box(4300000, 2800000, 4301000, 2801000)
        self.other = box(4400000, 2900000, 4401000, 2901000)
        self.scope = gpd.GeoDataFrame(
            {"ags": ["09775135", "09162000"], "geom": [self.boundary, self.other]},
            geometry="geom",
            crs=3035,
        )
        self.near = LineString([(4299750, 2800100), (4299750, 2800900)])
        self.far = LineString([(4299400, 2800100), (4299400, 2800900)])

    def clip(self, buffer_m=0, target_crs=3035, state_prefix=None):
        with patch.object(utils, "get_envelop", return_value=self.scope):
            geometry, method, count = utils.get_clip_geometry(
                target_crs,
                self.infdb,
                state_prefix=state_prefix,
                buffer_m=buffer_m,
            )
        return wkt.loads(geometry), method, count

    def test_buffer_recovers_border_road_and_keeps_disjoint_scope(self):
        exact, _, _ = self.clip()
        buffered, method, count = self.clip(utils.get_clip_buffer_m(self.infdb, "basemap"))
        self.assertFalse(exact.intersects(self.near))
        self.assertTrue(buffered.intersects(self.near))
        self.assertFalse(buffered.intersects(self.far))
        self.assertTrue(buffered.covers(exact))
        self.assertTrue(buffered.covers(self.other))
        self.assertEqual((method, count), ("buffered", 2))

    def test_zero_preserves_exact_clip_for_other_sources(self):
        geometry, method, count = self.clip()
        self.assertTrue(geometry.equals(self.boundary.union(self.other)))
        self.assertEqual((method, count), ("exact", 2))

    def test_buffer_uses_meters_with_geographic_output(self):
        geometry, _, _ = self.clip(500, target_crs=4326, state_prefix="09775135")
        metric = gpd.GeoSeries([geometry], crs=4326).to_crs(3035).iloc[0]
        self.assertAlmostEqual(self.boundary.bounds[0] - metric.bounds[0], 500, places=2)
        self.assertTrue(metric.intersects(self.near))
        self.assertFalse(metric.intersects(self.other))

    def test_config_default_zero_custom_and_invalid_buffers(self):
        for source in ("osm", "basemap"):
            for value, expected in ((None, 500), (0, 0), ("750", 750)):
                with self.subTest(source=source, value=value):
                    self.infdb.get_config_value.return_value = value
                    self.assertEqual(utils.get_clip_buffer_m(self.infdb, source), expected)
            for value in (-1, "nan", "inf", "invalid"):
                with self.subTest(source=source, value=value):
                    self.infdb.get_config_value.return_value = value
                    with self.assertRaises(ValueError):
                        utils.get_clip_buffer_m(self.infdb, source)

    def test_osm_passes_default_buffer_and_copies_whole_features(self):
        engine = self.infdb.get_db_engine.return_value
        connection = engine.connect.return_value.__enter__.return_value
        with (
            patch.object(utils, "if_active", return_value=True),
            patch.object(utils, "get_clip_geometry", return_value=(self.boundary.wkt, "buffered", 1)) as clip,
            patch.object(osm, "_staging_is_populated", return_value=True),
            patch.object(osm, "_list_base_tables", return_value=["road_line"]),
            patch.object(osm, "_spatial_columns", return_value={"road_line": ("geom", 25832)}),
        ):
            self.assertTrue(osm.load(self.infdb))
        clip.assert_called_once_with(target_crs=25832, infdb=self.infdb, buffer_m=500)
        queries = [str(call.args[0]) for call in connection.execute.call_args_list]
        self.assertTrue(any("SELECT t.*" in q and "ST_Intersects" in q for q in queries))
        self.assertFalse(any("ST_Intersection(" in q for q in queries))

    def test_basemap_passes_default_buffer_to_gdal_import(self):
        def config(keys):
            return {
                "status": "active",
                "filter": ["by"],
                "layer": ["verkehrslinie"],
                "schema": "opendata",
                "prefix": "basemap",
            }.get(keys[-1])

        self.infdb.get_config_value.side_effect = config
        self.infdb.get_config_path.return_value = "/private/tmp/boundary-clip-test"
        with (
            patch.object(basemap.os, "makedirs"),
            patch.object(utils, "get_links", return_value=["unused"]),
            patch.object(utils, "get_file_from_url", return_value=("unused", "basemap-01", ".gpkg")),
            patch.object(utils, "download_files"),
            patch.object(utils, "get_file", return_value="unused"),
            patch.object(utils, "import_layers") as import_layers,
        ):
            with self.assertRaises(SystemExit) as result:
                basemap.load(self.infdb)
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(import_layers.call_args.kwargs["clip_buffer_m"], 500)

    def test_import_layers_passes_buffer_to_clip_geometry(self):
        self.infdb.get_db_parameters_dict.return_value = {"epsg": 3035}
        with (
            patch.object(utils, "_pg_connstring_for_gdal", return_value="unused"),
            patch.object(utils, "get_clip_geometry", return_value=(None, None, None)) as clip,
            patch.object(utils, "_ogr2ogr"),
        ):
            with self.assertRaisesRegex(RuntimeError, "no usable clip geometry"):
                utils.import_layers("unused", ["verkehrslinie"], "opendata", self.infdb, clip_buffer_m=500)
        clip.assert_called_once_with(target_crs=3035, infdb=self.infdb, buffer_m=500)


class MunicipalityRoadSelectionTest(unittest.TestCase):
    def test_actual_sql_selects_border_and_crossing_roads_in_both_steps(self):
        boundary = box(4300000, 2800000, 4301000, 2801000)
        roads = {
            1: LineString([(4300100, 2800100), (4300900, 2800100)]),  # interior
            2: LineString([(4299750, 2800100), (4299750, 2800900)]),  # 250 m outside
            3: LineString([(4299400, 2800100), (4299400, 2800900)]),  # 600 m outside
            4: LineString([(4298000, 2800500), (4300100, 2800500)]),  # centroid outside buffer
        }
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS opendata")
            db.execute(
                "CREATE TABLE opendata.basemap_verkehrslinie "
                "(ogc_fid INTEGER, klasse TEXT, objektart TEXT, geom TEXT, name TEXT, name_kurz TEXT)"
            )
            db.execute("CREATE TABLE opendata.bkg_vg5000_gem (ags TEXT, geom TEXT)")
            db.execute("INSERT INTO opendata.bkg_vg5000_gem VALUES (?, ?)", ("09775135", boundary.wkt))
            db.executemany(
                "INSERT INTO opendata.basemap_verkehrslinie VALUES (?, 'Gemeindestraße', "
                "'Strassenachse', ?, 'Silcherstraße', NULL)",
                [(i, g.wkt) for i, g in roads.items()],
            )
            # Execute the actual SELECTs using GEOS-backed spatial functions.
            # All fixture coordinates are EPSG:3035; reprojection is tested above.
            db.create_function("ST_Transform", 2, lambda geom, srid: geom)
            db.create_function("ST_SRID", 1, lambda geom: 3035)
            db.create_function("ST_Buffer", 2, lambda geom, distance: wkt.loads(geom).buffer(distance).wkt)
            db.create_function("ST_Intersects", 2, lambda a, b: wkt.loads(a).intersects(wkt.loads(b)))
            db.create_function("ST_Centroid", 1, lambda geom: wkt.loads(geom).centroid.wkt)
            db.create_function("ST_Within", 2, lambda a, b: wkt.loads(a).within(wkt.loads(b)))
            for filename in ("00_a_create_temp_table.sql", "01_a_building_address.sql"):
                with self.subTest(filename=filename):
                    sql = (WAYS / "sql" / filename).read_text()
                    # Use the real FROM/JOIN predicate, without PostgreSQL-only casts/DDL.
                    join = sql.split("FROM {input_schema}.basemap_verkehrslinie v", 1)[1]
                    join = join.split("\n),\ndumped AS (" if filename.startswith("00") else ";", 1)[0]
                    query = "SELECT v.ogc_fid FROM {input_schema}.basemap_verkehrslinie v" + join
                    params = {"input_schema": "opendata", "ags": "09775135", "boundary_buffer_m": 500}
                    self.assertEqual({r[0] for r in db.execute(query.format(**params))}, {1, 2, 4})
                    params["boundary_buffer_m"] = 0
                    self.assertEqual({r[0] for r in db.execute(query.format(**params))}, {1, 4})

    def test_overlapping_scopes_have_distinct_ids_and_direct_address_matches(self):
        boundary = box(4300000, 2800000, 4301000, 2801000)
        road = LineString([(4300100, 2800100), (4300900, 2800100)])
        scopes = ("09775135", "09775136")
        with sqlite3.connect(":memory:") as db:
            db.execute("ATTACH DATABASE ':memory:' AS opendata")
            db.execute(
                "CREATE TABLE opendata.basemap_verkehrslinie (ogc_fid INTEGER, klasse TEXT, objektart TEXT, geom TEXT)"
            )
            db.execute("CREATE TABLE opendata.bkg_vg5000_gem (ags TEXT, geom TEXT)")
            db.executemany("INSERT INTO opendata.bkg_vg5000_gem VALUES (?, ?)", [(ags, boundary.wkt) for ags in scopes])
            db.execute(
                "INSERT INTO opendata.basemap_verkehrslinie VALUES (1, 'Gemeindestraße', 'Strassenachse', ?)",
                (road.wkt,),
            )
            db.create_function("ST_Transform", 2, lambda geom, srid: geom)
            db.create_function("ST_SRID", 1, lambda geom: 3035)
            db.create_function("ST_Buffer", 2, lambda geom, distance: wkt.loads(geom).buffer(distance).wkt)
            db.create_function("ST_Intersects", 2, lambda a, b: wkt.loads(a).intersects(wkt.loads(b)))
            db.create_function("ST_Centroid", 1, lambda geom: wkt.loads(geom).centroid.wkt)
            db.create_function("ST_Within", 2, lambda a, b: wkt.loads(a).within(wkt.loads(b)))
            sql = (WAYS / "sql/00_a_create_temp_table.sql").read_text()
            src = sql.split("WITH src AS (", 1)[1].split("\n),\ndumped AS (", 1)[0]
            # SQLite's concatenation coerces values to text; remove only PG casts.
            query = "WITH src AS (" + src.replace("::text", "") + ") SELECT src_id FROM src"
            ids = [
                db.execute(query.format(input_schema="opendata", ags=ags, boundary_buffer_m=500)).fetchone()[0]
                for ags in scopes
            ]
            self.assertEqual(ids, [ags + ":1" for ags in scopes])
            self.assertEqual(len(set(ids)), 2)  # LHD street_id is a global primary key.

            db.execute("CREATE TABLE ways_tem (id TEXT, klasse TEXT)")
            db.executemany("INSERT INTO ways_tem VALUES (?, 'Gemeindestraße')", [(i,) for i in ids])
            db.execute("CREATE TABLE buildings (id INTEGER, address_street_id INTEGER, gemeindeschluessel TEXT)")
            db.executemany("INSERT INTO buildings VALUES (?, 1, ?)", list(enumerate(scopes)))
            sql = (WAYS / "sql/01_b_assign_buildings_to_ways.sql").read_text()
            join = sql.split("LEFT JOIN ways_tem direct_way", 1)[1].split("-- Nearest suitable way", 1)[0]
            query = "SELECT direct_way.id FROM buildings b LEFT JOIN ways_tem direct_way" + join
            query = query.replace("::boolean", "").replace("::text", "")
            query += " WHERE b.gemeindeschluessel = '{ags}'"
            for ags, expected in zip(scopes, ids, strict=True):
                self.assertEqual(
                    db.execute(query.format(ags=ags, use_address_information="true")).fetchone()[0], expected
                )

    def test_lhd_replacement_removes_old_ids_only_for_current_scope(self):
        sql = (ROOT / "tools/linear-heat-density/sql/01_calc_linear_heat_density.sql").read_text()
        # Execute the real cleanup statement; missing cleanup must fail the test.
        start = sql.find("DELETE FROM")
        self.assertNotEqual(start, -1)
        delete = sql[start:].split(";", 1)[0]
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE lhd (street_id TEXT PRIMARY KEY, gemeindeschluessel TEXT)")
            db.executemany(
                "INSERT INTO lhd VALUES (?, ?)",
                [("1", "09775135"), ("old-split", "09775135"), ("09775136:1", "09775136")],
            )
            db.execute(delete.format(output_schema="main", output_table="lhd", ags="09775135"))
            self.assertEqual(
                db.execute("SELECT street_id, gemeindeschluessel FROM lhd").fetchall(), [("09775136:1", "09775136")]
            )
            db.execute("INSERT INTO lhd VALUES ('09775135:1', '09775135')")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lhd").fetchone()[0], 2)

    def test_tool_passes_default_zero_and_custom_buffer_to_sql(self):
        for value, expected in ((None, 500), (0, 0), (750, 750)):
            infdb = MagicMock()
            infdb.prepare_source_views.side_effect = lambda _db, _tool, params, **_kwargs: params
            infdb.get_config_value.side_effect = lambda keys, value=value: (
                value if keys[-1] == "boundary_buffer_m" else None
            )
            with patch.object(ways_main, "InfDB", return_value=infdb), patch.object(ways_main, "preflight_tool"):
                ways_main.main()
            params = infdb.connect.return_value.__enter__.return_value.execute_sql_files.call_args.kwargs[
                "format_params"
            ]
            self.assertEqual(params["boundary_buffer_m"], expected)

    def test_invalid_tool_buffer_fails_before_sql(self):
        for value in (-1, "nan", "inf", "invalid"):
            infdb = MagicMock()
            infdb.prepare_source_views.side_effect = lambda _db, _tool, params, **_kwargs: params
            infdb.get_config_value.side_effect = lambda keys, value=value: (
                value if keys[-1] == "boundary_buffer_m" else None
            )
            with patch.object(ways_main, "InfDB", return_value=infdb), self.assertRaises(ValueError):
                ways_main.main()
            infdb.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
