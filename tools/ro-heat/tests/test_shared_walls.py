"""Offline checks of shared-wall SQL expressions and their actual RC effect."""

import math
import sqlite3
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import shared_walls, tabula_handling

SHAPELY_AVAILABLE = True
try:
    import shapely
    from shapely import affinity
    from shapely.geometry import GeometryCollection, Point, Polygon
except ImportError:
    SHAPELY_AVAILABLE = False

SQL_PATH = Path(__file__).resolve().parents[1] / "sql" / "01_get_shared_wall_surfaces.sql"


def sql_block(sql, name):
    return sql.split(f"-- BEGIN {name}\n", 1)[1].split(f"-- END {name}", 1)[0].strip()


@unittest.skipIf(not SHAPELY_AVAILABLE, "Shapely is needed for offline geometric checks")
class SharedWallGeometryTest(unittest.TestCase):
    """Execute production normal/projection/predicate SQL in SQLite with GEOS UDFs.

    This checks the SQL's mathematics, including Z, without a PostGIS server.
    ST_Dump/LATERAL, the GiST candidate lookup and PostgreSQL planning are not run.
    """

    def setUp(self):
        self.sql = SQL_PATH.read_text().format(**shared_walls.get_query_parameters({"enabled": True}, "test"))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for name, function in [("sqrt", math.sqrt), ("cos", math.cos), ("radians", math.radians)]:
            self.db.create_function(name, 1, lambda value, f=function: None if value is None else f(value))
        self.db.create_function("atan2", 2, lambda y, x: math.atan2(y, x) if x is not None and y is not None else None)
        for name, ordinate in [("ST_X", "x"), ("ST_Y", "y"), ("ST_Z", "z")]:
            self.db.create_function(name, 1, lambda value, o=ordinate: getattr(shapely.from_wkt(value), o))
        self.db.create_function(
            "ST_Translate", 4, lambda value, x, y, z: affinity.translate(shapely.from_wkt(value), x, y, z).wkt
        )
        self.db.create_function("ST_RotateX", 2, self.rotate_x)
        self.db.create_function("ST_RotateY", 2, self.rotate_y)
        self.db.create_function("Box3D", 1, lambda value: value)
        self.db.create_function(
            "ST_ZMin",
            1,
            lambda value: float(shapely.get_coordinates(shapely.from_wkt(value), include_z=True)[:, 2].min()),
        )
        self.db.create_function(
            "ST_ZMax",
            1,
            lambda value: float(shapely.get_coordinates(shapely.from_wkt(value), include_z=True)[:, 2].max()),
        )
        self.db.create_function("ST_Force2D", 1, lambda value: shapely.force_2d(shapely.from_wkt(value)).wkt)
        self.db.create_function("ST_IsValid", 1, lambda value: int(shapely.from_wkt(value).is_valid))
        self.db.create_function(
            "ST_Intersection", 2, lambda a, b: shapely.from_wkt(a).intersection(shapely.from_wkt(b)).wkt
        )
        self.db.create_function("ST_Area", 1, lambda value: shapely.from_wkt(value).area)
        self.db.create_function("ST_UnaryUnion", 1, lambda value: shapely.unary_union(shapely.from_wkt(value)).wkt)

        class Collect:
            def __init__(self):
                self.geometries = []

            def step(self, value):
                if value is not None:
                    self.geometries.append(shapely.from_wkt(value))

            def finalize(self):
                return GeometryCollection(self.geometries).wkt

        self.db.create_aggregate("ST_Collect", 1, Collect)
        self.db.create_function("ST_ExteriorRing", 1, lambda value: shapely.from_wkt(value).exterior.wkt)
        self.db.create_function("ST_PointN", 2, lambda value, n: Point(shapely.from_wkt(value).coords[n - 1]).wkt)

    @staticmethod
    def rotate_x(value, angle):
        c, s = math.cos(angle), math.sin(angle)
        return affinity.affine_transform(shapely.from_wkt(value), [1, 0, 0, 0, c, -s, 0, s, c, 0, 0, 0]).wkt

    @staticmethod
    def rotate_y(value, angle):
        c, s = math.cos(angle), math.sin(angle)
        return affinity.affine_transform(shapely.from_wkt(value), [c, 0, s, 0, 1, 0, -s, 0, c, 0, 0, 0]).wkt

    def normal(self, polygon, block):
        points = [Point(p).wkt for p in polygon.exterior.coords]
        edges = list(zip(points, points[1:], strict=False))
        values = ", ".join("(?, ?)" for _ in edges)
        return self.db.execute(
            f"WITH edges(pg, npt) AS (VALUES {values}) SELECT {sql_block(self.sql, block)} FROM edges",
            [value for edge in edges for value in edge],
        ).fetchone()

    def test_geometry_rows_with_duplicate_surface_paths_have_independent_normals(self):
        # Emulate only ST_Dump/ST_DumpPoints; execute the real window, grouping
        # and normal join, including the production face identifier expression.
        self.db.executescript("""
            CREATE TABLE bs(source_row, building_objectid, surface_gmlid);
            CREATE TABLE fd(source_row, path, geom);
            CREATE TABLE points(face, path, geom);
        """)
        a = self.wall()
        b = Polygon(list(a.exterior.coords)[::-1])
        for source_row, polygon in enumerate([a, b], 1):
            self.db.execute("INSERT INTO bs VALUES (?, 'a', 'wall')", (source_row,))
            self.db.execute("INSERT INTO fd VALUES (?, 1, ?)", (source_row, polygon.wkt))
            self.db.executemany(
                "INSERT INTO points VALUES (?, ?, ?)",
                [(polygon.wkt, path, Point(point).wkt) for path, point in enumerate(polygon.exterior.coords)],
            )
        face_select = self.sql.split("WITH faces AS (\n", 1)[1].split("    FROM ", 1)[0]
        ctes = self.sql.split("edges AS (\n", 1)[1].split("),\nface_flags AS (", 1)[0]
        ctes = ctes.replace(
            "CROSS JOIN LATERAL ST_DumpPoints(ST_ExteriorRing(f.face)) AS dp", "JOIN points dp ON dp.face = f.face"
        )
        query = f"""
            WITH faces AS ({face_select} FROM bs JOIN fd USING (source_row)),
                 edges AS ({ctes})
            SELECT nx, ny, nz FROM face_data
        """
        self.assertCountEqual(self.db.execute(query).fetchall(), [(24.0, 0.0, 0.0), (-24.0, 0.0, 0.0)])

    def overlap_result(self, a, b, result):
        an = self.normal(a, "normal")
        bn = self.normal(b, "neighbor normal")
        query = f"""
            WITH a(face, origin, nx, ny, nz) AS (VALUES (?, ?, ?, ?, ?)),
                 bf(geom) AS (VALUES (?)), bn(nx, ny, nz) AS (VALUES (?, ?, ?)),
                 ap AS (SELECT {sql_block(self.sql, "reference projection")} AS projected FROM a),
                 bp AS (SELECT {sql_block(self.sql, "neighbor projection")} AS projected FROM a, bf),
                 ba AS (SELECT {sql_block(self.sql, "reverse projection")} AS projected FROM a, bf, bn)
            SELECT {result} FROM a, bn, ap, bp, ba WHERE 1 {sql_block(self.sql, "overlap predicate")}
        """
        return self.db.execute(query, [a.wkt, Point(a.exterior.coords[0]).wkt, *an, b.wkt, *bn]).fetchone()

    def overlaps(self, a, b):
        return self.overlap_result(a, b, "1") is not None

    def shared_area(self, a, neighbors):
        pairs = [pair for b in neighbors if (pair := self.overlap_result(a, b, "ap.projected, bp.projected"))]
        if not pairs:
            return 0.0
        values = ", ".join("(?, ?, ?)" for _ in pairs)
        query = f"""
            WITH pairs(id, a_projected, b_projected) AS (VALUES {values}),
                 ap AS (SELECT id, a_projected AS projected FROM pairs),
                 bp AS (SELECT id, b_projected AS projected FROM pairs)
            SELECT {sql_block(self.sql, "shared area")} FROM ap JOIN bp USING (id)
        """
        return self.db.execute(query, [value for i, pair in enumerate(pairs) for value in (i, *pair)]).fetchone()[0]

    @staticmethod
    def wall(x=0.0, y0=0.0, y1=4.0, z0=0.0, z1=3.0):
        return Polygon([(x, y0, z0), (x, y1, z0), (x, y1, z1), (x, y0, z1)])

    def test_vertical_overlap_and_opposite_winding(self):
        a = self.wall()
        b = self.wall(y0=2, y1=6)
        self.assertTrue(self.overlaps(a, b))
        self.assertTrue(self.overlaps(b, a))
        self.assertTrue(self.overlaps(a, Polygon(list(b.exterior.coords)[::-1])))
        self.assertTrue(self.overlaps(a, a))

    def test_partial_height_and_overlapping_neighbor_contacts(self):
        a = self.wall(y1=10, z1=6)
        neighbors = [self.wall(y1=7), self.wall(y0=3, y1=10)]
        self.assertAlmostEqual(self.shared_area(a, neighbors), 30.0)
        self.assertAlmostEqual(self.shared_area(a, neighbors + [neighbors[0]]), 30.0)

    def test_disjoint_surface_faces_keep_uncovered_area(self):
        faces = [self.wall(y1=10, z1=6), self.wall(y0=12, y1=22, z1=6)]
        neighbors = [self.wall(y1=10)]
        contact_area = sum(self.shared_area(face, neighbors) for face in faces)
        self.assertAlmostEqual(contact_area, 30.0)
        flags = pd.DataFrame(
            [
                {
                    "building_objectid": "a",
                    "surface_gmlid": "wall",
                    "area": 120.0,
                    "is_shared": True,
                    "shared_area": contact_area,
                }
            ]
        )
        buildings = pd.DataFrame([{"building_objectid": "a", "wall_area": 160.0, "window_area": 0.0}])
        self.assertEqual(shared_walls.apply_shared_walls(buildings, flags).iloc[0].wall_area, 130.0)

    def test_only_confirmed_equal_temperature_neighbors_are_adiabatic(self):
        self.db.executescript("""
            CREATE TABLE b(building_objectid, surface_type);
            INSERT INTO b VALUES ('a', 'WallSurface'), ('heated', 'WallSurface'),
                                 ('garage', 'WallSurface'), ('unknown', 'WallSurface');
        """)
        self.db.create_function("ST_GeometryType", 1, lambda value: "ST_Polygon")
        for confirmed, expected in [([], []), (["heated"], ["heated"])]:
            with self.subTest(confirmed=confirmed):
                parameters = shared_walls.get_query_parameters(
                    {"enabled": True, "adiabatic_neighbor_ids": confirmed}, "test"
                )
                query = SQL_PATH.read_text().format(**parameters)
                # Run the real neighbor WHERE clause; only replace the spatial
                # index preselection, which is covered by the geometric tests.
                predicate = query.split("WHERE b.surface_type", 1)[1].split("-- BEGIN overlap predicate", 1)[0]
                predicate = predicate.replace("AND b.geometry && ST_Expand(a.face, 0.05)", "")
                candidates = self.db.execute(f"""
                    WITH a(building_objectid) AS (VALUES ('a')), bf(geom) AS (VALUES ('wall'))
                    SELECT b.building_objectid FROM b, a, bf WHERE b.surface_type {predicate}
                    ORDER BY b.building_objectid
                """).fetchall()
                self.assertEqual([row[0] for row in candidates], expected)

    def test_distance_tolerance(self):
        self.assertTrue(self.overlaps(self.wall(), self.wall(x=0.049)))
        self.assertFalse(self.overlaps(self.wall(), self.wall(x=0.051)))

    def test_angle_tolerance(self):
        a = self.wall(z1=0.5)
        for angle, expected in [(0.5, True), (2.0, False)]:
            b = shapely.from_wkt(self.rotate_y(a.wkt, math.radians(angle)))
            self.assertEqual(self.overlaps(a, b), expected)

    def test_overlap_threshold_is_strict(self):
        parameters = shared_walls.get_query_parameters({"enabled": True, "min_overlap_area": 3}, "test")
        self.sql = SQL_PATH.read_text().format(**parameters)
        self.assertFalse(self.overlaps(self.wall(), self.wall(y0=3)))
        self.assertTrue(self.overlaps(self.wall(), self.wall(y0=2.9)))

    def test_edge_point_and_small_area_are_not_shared(self):
        a = self.wall()
        for b in [self.wall(y0=4, y1=8), self.wall(y0=4, z0=3, z1=6), self.wall(y0=3.98), self.wall(z0=4, z1=7)]:
            with self.subTest(b=b.wkt):
                self.assertFalse(self.overlaps(a, b))
        self.assertTrue(self.overlaps(a, self.wall(y0=3.96)))

    def test_holes_and_invalid_faces(self):
        a = Polygon(self.wall().exterior.coords, [self.wall(y0=1, y1=3, z0=1, z1=2).exterior.coords])
        self.assertFalse(self.overlaps(a, self.wall(y0=1.1, y1=2.9, z0=1.1, z1=1.9)))
        bowtie = Polygon([(0, 0, 0), (0, 4, 3), (0, 0, 3), (0, 4, 0)])
        self.assertFalse(self.overlaps(self.wall(), bowtie))

    def test_rotated_and_sloped_planes_at_map_coordinates(self):
        a, b = self.wall(), self.wall(y0=2, y1=6)
        for angle in [0.2, 1.1]:
            transformed = []
            for p in [a, b]:
                p = shapely.from_wkt(self.rotate_x(p.wkt, angle))
                p = shapely.from_wkt(self.rotate_y(p.wkt, 0.3))
                p = affinity.rotate(p, 27, origin=(0, 0))
                transformed.append(affinity.translate(p, 4500000, 3000000, 500))
            self.assertTrue(self.overlaps(*transformed))

    def test_crossing_and_nonplanar_walls(self):
        a = self.wall()
        crossing = Polygon([(-2, 2, 0), (2, 2, 0), (2, 2, 3), (-2, 2, 3)])
        warped = Polygon([(0, 0, 0), (0, 4, 0), (0.5, 4, 3), (0, 0, 3)])
        self.assertFalse(self.overlaps(a, crossing))
        self.assertFalse(self.overlaps(a, warped))


class SharedWallModelTest(unittest.TestCase):
    def setUp(self):
        self.buildings = pd.DataFrame(
            [
                {
                    "building_objectid": "a",
                    "wall_area": 80.0,
                    "window_area": 20.0,
                    "floor_area": 40.0,
                    "floor_number": 2,
                    "roof_area": 40.0,
                    "building_type": "SFH",
                    "construction_year": 1980,
                    "outer_wall": 2000,
                    "rooftop": 1980,
                    "window": 1980,
                }
            ]
        )

    def flags(self, area, shared=True):
        return pd.DataFrame(
            [
                {
                    "building_objectid": "a",
                    "surface_gmlid": "wall",
                    "is_shared": shared,
                    "area": area,
                    "shared_area": area if shared else 0.0,
                }
            ]
        )

    def tabula(self):
        rows = []
        for component, r, c in [
            ("OuterWall", 2, 100),
            ("InnerWall", 0.01, 300),
            ("Window", 0.5, 0),
            ("GroundFloor", 4, 150),
            ("Rooftop", 4, 100),
        ]:
            inner = component == "InnerWall"
            rows.append(
                {
                    "element_name": component,
                    "R": r,
                    "C": c,
                    "building_type": "standard" if inner else "SFH",
                    "construction_data": "tabula_de_standard" if inner else "tabula_de_standard_1_SFH",
                    "start_year": 1900,
                    "end_year": 2100,
                }
            )
            if component == "OuterWall":
                rows.append({**rows[-1], "construction_data": "tabula_de_retrofit_1_SFH"})
        return pd.DataFrame(rows)

    def test_capacitance_only_and_area_ratio(self):
        updated = shared_walls.apply_shared_walls(self.buildings, self.flags(25))
        row = updated.iloc[0]
        self.assertEqual((row.wall_area, row.window_area, row.shared_wall_area), (60, 15, 25))
        r, c = tabula_handling.calculate_rc_values(self.tabula(), row, 0.8)
        self.assertAlmostEqual(1 / r, (60 / 2 + 15 / 0.5 + 40 / 4 + 40 / 4) * 0.8)
        self.assertAlmostEqual(c, (60 * 100 + (40 * 2.5 + 25) * 300 + 40 * 150 + 40 * 100) * 0.8)
        old_r, old_c = tabula_handling.calculate_rc_values(self.tabula(), self.buildings.iloc[0], 0.8)
        self.assertGreater(r, old_r)
        self.assertGreater(c, old_c)
        changed_inner_r = self.tabula()
        changed_inner_r.loc[changed_inner_r.element_name == "InnerWall", "R"] = 1000
        self.assertEqual((r, c), tabula_handling.calculate_rc_values(changed_inner_r, row, 0.8))

    def test_partial_overlap_retains_exposed_transmission(self):
        buildings = self.buildings.assign(wall_area=160.0, window_area=0.0)
        # A 60 m² surface touches its shorter neighbor over only 30 m².
        flags = self.flags(60).assign(shared_area=30.0)
        row = shared_walls.apply_shared_walls(buildings, flags).iloc[0]
        self.assertEqual((row.wall_area, row.window_area, row.shared_wall_area), (130, 0, 30))
        r, _ = tabula_handling.calculate_rc_values(self.tabula(), row)
        self.assertAlmostEqual(1 / r, 130 / 2 + 40 / 4 + 40 / 4)

    def test_no_overlap_preserves_legacy_values(self):
        updated = shared_walls.apply_shared_walls(self.buildings, self.flags(25, False))
        pd.testing.assert_frame_equal(updated.drop(columns="shared_wall_area"), self.buildings)
        self.assertEqual(
            tabula_handling.calculate_rc_values(self.tabula(), updated.iloc[0]),
            tabula_handling.calculate_rc_values(self.tabula(), self.buildings.iloc[0]),
        )

    def test_empty_sql_result_preserves_legacy_values(self):
        flags = pd.DataFrame(columns=["building_objectid", "surface_gmlid", "is_shared", "area", "shared_area"])
        updated = shared_walls.apply_shared_walls(self.buildings, flags)
        pd.testing.assert_frame_equal(updated.drop(columns="shared_wall_area"), self.buildings)
        self.assertEqual(updated.shared_wall_area.tolist(), [0.0])
        self.assertNotIn("shared_wall_area", self.buildings)

    def test_full_facade_and_excess_geometric_area(self):
        updated = shared_walls.apply_shared_walls(self.buildings, self.flags(120)).iloc[0]
        self.assertEqual((updated.wall_area, updated.window_area, updated.shared_wall_area), (0, 0, 100))
        self.assertGreater(tabula_handling.calculate_rc_values(self.tabula(), updated)[0], 0)

    def test_unmatched_building_and_multiple_surfaces(self):
        flags = pd.concat(
            [
                self.flags(10),
                self.flags(15).assign(surface_gmlid="second"),
                self.flags(1000).assign(building_objectid="neighbor"),
            ],
            ignore_index=True,
        )
        updated = shared_walls.apply_shared_walls(self.buildings, flags).iloc[0]
        self.assertEqual(updated.shared_wall_area, 25)
        self.assertEqual(updated.wall_area + updated.window_area + updated.shared_wall_area, 100)

    def test_default_off_and_parameter_validation(self):
        self.assertIsNone(shared_walls.get_query_parameters({}, "test"))
        self.assertIsNone(shared_walls.get_query_parameters({"enabled": False}, "test"))
        for settings in [
            {"enabled": "false"},
            {"enabled": True, "distance_tolerance": -1},
            {"enabled": True, "angle_tolerance_degrees": 90},
            {"enabled": True, "min_overlap_area": float("nan")},
            {"enabled": True, "surface_schema": "opendata; DROP TABLE buildings"},
        ]:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                shared_walls.get_query_parameters(settings, "test")
        query = SQL_PATH.read_text().format(**shared_walls.get_query_parameters({"enabled": True}, "test"))
        self.assertIn("b.building_objectid <> a.building_objectid", query)
        self.assertIn("b.geometry && ST_Expand(a.face, 0.05)", query)
        self.assertNotIn("b.gemeindeschluessel", query)
        self.assertIn("BOOL_OR(shared_area > 0)", query)

    def test_neighbor_identifier_validation_and_empty_default(self):
        parameters = shared_walls.get_query_parameters({"enabled": True}, "test")
        self.assertEqual(parameters["adiabatic_neighbor_ids"], "NULL")
        parameters = shared_walls.get_query_parameters(
            {"enabled": True, "adiabatic_neighbor_ids": ["DEBY_123", "wall.building:2-ä"]}, "test"
        )
        self.assertEqual(parameters["adiabatic_neighbor_ids"], "'DEBY_123', 'wall.building:2-ä'")
        for value in ["heated", None, [None], [1], [""], ["x' OR TRUE --"], ["x\\y"], ["x\n"]]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                shared_walls.get_query_parameters({"enabled": True, "adiabatic_neighbor_ids": value}, "test")


if __name__ == "__main__":
    unittest.main()
