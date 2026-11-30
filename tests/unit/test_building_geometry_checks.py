"""Read-only geometry checks for basedata buildings (#136).

The checks follow the data-quality check format of feature/silent-error-check:
a leading ``-- key: value`` header and a SELECT that returns one row per
violation. The SQL tests need INFDB_TEST_POSTGIS_DSN (see postgis_scratch.py).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgis_scratch import DSN, ROOT, SKIP_REASON, connect, execute, scratch_database  # noqa: E402

CHECK_DIR = ROOT / "tools/infdb-basedata-buildings/checks/sql"
CHECKS = ["building_geometry_invalid", "building_geometry_srid", "building_geometry_implausible_shape"]
FORMAT_PARAMS = {"output_schema": "basedata", "ags": "09185149", "EPSG": 3035}


def header(sql: str) -> dict[str, str]:
    """Reads the leading ``-- key: value`` block like the check runner does."""
    meta = {}
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("--"):
            break
        key, sep, value = stripped[2:].partition(":")
        if sep:
            meta[key.strip().lower()] = value.strip()
    return meta


class CheckFormatTest(unittest.TestCase):
    def test_checks_declare_a_warning_header(self):
        for name in CHECKS:
            meta = header((CHECK_DIR / f"{name}.sql").read_text(encoding="utf-8"))
            self.assertEqual(meta["name"], name)
            self.assertEqual(meta["tool"], "infdb-basedata-buildings")
            self.assertEqual(meta["severity"], "warn")
            self.assertTrue(meta["description"])
            self.assertEqual(int(meta["threshold"]), 0)

    def test_checks_only_need_the_tool_format_params(self):
        for name in CHECKS:
            sql = (CHECK_DIR / f"{name}.sql").read_text(encoding="utf-8").format(**FORMAT_PARAMS)
            self.assertNotIn("{", sql)


@unittest.skipUnless(DSN, SKIP_REASON)
class BuildingGeometryCheckSqlTest(unittest.TestCase):
    BUILDINGS = [
        # objectid, ags, footprint WKT, SRID
        ("ok_square", "09185149", "MULTIPOLYGON(((0 0,10 0,10 10,0 10,0 0)))", 3035),
        ("ok_row_house", "09185149", "MULTIPOLYGON(((0 0,100 0,100 5,0 5,0 0)))", 3035),
        ("bow_tie", "09185149", "MULTIPOLYGON(((0 0,10 10,10 0,0 10,0 0)))", 3035),
        ("empty", "09185149", "MULTIPOLYGON EMPTY", 3035),
        ("wrong_srid", "09185149", "MULTIPOLYGON(((0 0,10 0,10 10,0 10,0 0)))", 25832),
        ("sliver", "09185149", "MULTIPOLYGON(((0 0,100 0,100 1,0 1,0 0)))", 3035),
        (
            "scattered",
            "09185149",
            "MULTIPOLYGON(((0 0,10 0,10 10,0 10,0 0)),((210 0,220 0,220 10,210 10,210 0)))",
            3035,
        ),
        ("other_ags_bow_tie", "09185139", "MULTIPOLYGON(((0 0,10 10,10 0,0 10,0 0)))", 3035),
    ]

    def setUp(self):
        database = scratch_database()
        dsn = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.conn = connect(dsn)
        self.addCleanup(self.conn.close)
        execute(
            self.conn,
            "CREATE SCHEMA basedata; CREATE TABLE basedata.buildings "
            "(objectid TEXT, gemeindeschluessel TEXT, geom GEOMETRY, centroid GEOMETRY)",
        )
        for objectid, ags, wkt, srid in self.BUILDINGS:
            execute(
                self.conn,
                f"INSERT INTO basedata.buildings SELECT '{objectid}', '{ags}', g, ST_PointOnSurface(g) "
                f"FROM ST_GeomFromText('{wkt}', {srid}) g",
            )
        execute(self.conn, "INSERT INTO basedata.buildings VALUES ('no_geom', '09185149', NULL, NULL)")
        execute(
            self.conn,
            "INSERT INTO basedata.buildings SELECT 'bad_centroid', '09185149', "
            "ST_GeomFromText('MULTIPOLYGON(((0 0,10 0,10 10,0 10,0 0)))', 3035), "
            "ST_SetSRID(ST_MakePoint('Infinity'::float8, 0), 3035)",
        )

    def flagged(self, name):
        """Runs a check in a read-only transaction and returns the flagged building IDs."""
        sql = (CHECK_DIR / f"{name}.sql").read_text(encoding="utf-8").format(**FORMAT_PARAMS)
        self.conn.autocommit = False
        try:
            with self.conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(sql)
                return sorted(row[0] for row in cur.fetchall())
        finally:
            self.conn.rollback()
            self.conn.autocommit = True

    def test_invalid_empty_and_missing_geometries(self):
        self.assertEqual(self.flagged("building_geometry_invalid"), ["bad_centroid", "bow_tie", "empty", "no_geom"])

    def test_srid_differs_from_configured_epsg(self):
        self.assertEqual(self.flagged("building_geometry_srid"), ["wrong_srid"])

    def test_slivers_and_scattered_parts(self):
        self.assertEqual(self.flagged("building_geometry_implausible_shape"), ["scattered", "sliver"])


if __name__ == "__main__":
    unittest.main()
