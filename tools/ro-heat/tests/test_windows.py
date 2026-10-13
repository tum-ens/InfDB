"""Local tests for the area and orientation estimates used by facade windows."""

import json
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import windows


def polygon(points, holes=()):
    return {"type": "Polygon", "coordinates": [points, *holes]}


class WindowDataFrameTest(unittest.TestCase):
    def setUp(self):
        self.buildings = pd.DataFrame({"building_objectid": ["a", "b"], "window_area": [30.0, 12.0]})
        self.east = polygon([[0, 0, 0], [0, 10, 0], [0, 10, 3], [0, 0, 3], [0, 0, 0]])
        self.south = polygon([[0, 0, 0], [20, 0, 0], [20, 0, 3], [0, 0, 3], [0, 0, 0]])

    def test_cardinal_allocation_preserves_each_buildings_existing_area(self):
        result = windows.build_window_dataframe(self.buildings, g_value=0.5, shading=0.8, frame_fraction=0.1)
        self.assertEqual(list(result.columns), windows.WINDOW_COLUMNS)
        self.assertEqual(len(result), 8)
        self.assertEqual(result.groupby("id")["area"].sum().to_dict(), {"a": 30.0, "b": 12.0})
        for _, rows in result.groupby("id"):
            self.assertEqual(rows["orientation"].tolist(), [0.0, 90.0, 180.0, 270.0])
        self.assertTrue((result["tilt"] == 90.0).all())
        self.assertTrue((result["g_value"] == 0.5).all())
        self.assertTrue((result["shading"] == 0.8).all())
        self.assertTrue((result["frame_fraction"] == 0.1).all())

    def test_lod2_allocation_uses_wall_area_and_outward_normal(self):
        faces = pd.DataFrame(
            {
                "building_objectid": ["a", "a", "b", "outside"],
                "geometry": [self.east, json.dumps(self.south), self.east, None],
            }
        )
        result = windows.build_window_dataframe(self.buildings, faces)
        self.assertEqual(result["id"].tolist(), ["a", "a", "b"])
        self.assertEqual(result["area"].tolist(), [10.0, 20.0, 12.0])
        self.assertEqual(result["orientation"].tolist(), [90.0, 180.0, 90.0])

    def test_all_cardinal_normals_and_reversed_winding(self):
        north = polygon(list(reversed(self.south["coordinates"][0])))
        west = polygon(list(reversed(self.east["coordinates"][0])))
        for face, expected in ((north, 0.0), (self.east, 90.0), (self.south, 180.0), (west, 270.0)):
            with self.subTest(orientation=expected):
                self.assertEqual(windows.get_wall_properties(face)[1], expected)

    def test_large_projected_coordinates_and_holes(self):
        hole = [[0, 2, 1], [0, 4, 1], [0, 4, 2], [0, 2, 2], [0, 2, 1]]
        face = polygon(self.east["coordinates"][0], [hole])
        for ring in face["coordinates"]:
            for point in ring:
                point[0] += 700000
                point[1] += 5300000
        self.assertEqual(windows.get_wall_properties(face), (28.0, 90.0))

    def test_oblique_wall_orientation(self):
        face = polygon([[0, 0, 0], [-10, 10, 0], [-10, 10, 3], [0, 0, 3], [0, 0, 0]])
        area, orientation = windows.get_wall_properties(face)
        self.assertAlmostEqual(area, 30 * 2**0.5)
        self.assertAlmostEqual(orientation, 45.0)

    def test_invalid_wall_geometry_is_rejected(self):
        faces = [
            {"type": "MultiPolygon", "coordinates": []},
            polygon([[0, 0], [0, 1], [1, 1], [0, 0]]),
            polygon([[0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]]),
            polygon([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 0, 0]]),
            polygon([[0, 0, 0], [0, 1, 0], [0, 1, 1], [1, 0, 0]]),
            polygon([[0, 0, 0], [0, 1, 0], [0, 1, float("nan")], [0, 0, 0]]),
        ]
        for face in faces:
            with self.subTest(face=face), self.assertRaises(ValueError):
                windows.get_wall_properties(face)

    def test_missing_lod2_faces_and_excessive_window_area_are_rejected(self):
        faces = pd.DataFrame({"building_objectid": ["a"], "geometry": [self.east]})
        with self.assertRaisesRegex(ValueError, "No LoD2 wall faces for building b"):
            windows.build_window_dataframe(self.buildings, faces)
        with self.assertRaisesRegex(ValueError, "exceeds wall area"):
            windows.build_window_dataframe(pd.DataFrame({"building_objectid": ["a"], "window_area": [31]}), faces)

    def test_invalid_area_and_ids_are_rejected(self):
        for area in (-1, float("nan"), float("inf")):
            with self.subTest(area=area), self.assertRaisesRegex(ValueError, "Invalid window_area"):
                windows.build_window_dataframe(pd.DataFrame({"building_objectid": ["a"], "window_area": [area]}))
        for ids in (["a", "a"], ["a", None]):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "IDs"):
                windows.build_window_dataframe(pd.DataFrame({"building_objectid": ids, "window_area": [1, 2]}))

    def test_invalid_optical_properties_are_rejected(self):
        for key in ("g_value", "shading", "frame_fraction"):
            for value in (-0.1, 1.1, float("nan")):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    windows.build_window_dataframe(self.buildings, **{key: value})

    def test_zero_area_and_empty_scope_keep_schema(self):
        for buildings in (self.buildings.iloc[:0], self.buildings.assign(window_area=0)):
            result = windows.build_window_dataframe(buildings)
            self.assertTrue(result.empty)
            self.assertEqual(list(result.columns), windows.WINDOW_COLUMNS)

    def test_entise_adapter_reduces_only_the_solar_aperture(self):
        frame = windows.build_window_dataframe(self.buildings, frame_fraction=0.2)
        result = windows.to_entise_windows(frame)
        self.assertEqual(
            list(result.columns),
            [
                "id",
                "area[m2]",
                "orientation[degree]",
                "tilt[degree]",
                "g_value[1]",
                "shading[1]",
            ],
        )
        areas = result.groupby("id")["area[m2]"].sum()
        self.assertAlmostEqual(areas["a"], 24.0)
        self.assertAlmostEqual(areas["b"], 9.6)
        self.assertEqual(frame.groupby("id")["area"].sum().to_dict(), {"a": 30.0, "b": 12.0})


if __name__ == "__main__":
    unittest.main()
