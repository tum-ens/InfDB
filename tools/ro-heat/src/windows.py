"""Prepare facade windows without changing the thermal envelope areas."""

import json
import math

import numpy as np
import pandas as pd

WINDOW_COLUMNS = ["id", "area", "orientation", "tilt", "g_value", "shading", "frame_fraction"]


def to_entise_windows(frame):
    """EnTiSe PVLib uses glazed area; it has no frame_fraction column.

    Keep the gross window area in the RC model and remove the frame only from
    the solar aperture. shading is the transmitted fraction (1 = unshaded).
    """
    result = frame.drop(columns="frame_fraction").copy()
    result["area"] *= 1 - frame["frame_fraction"]
    return result.rename(
        columns={
            "area": "area[m2]",
            "orientation": "orientation[degree]",
            "tilt": "tilt[degree]",
            "g_value": "g_value[1]",
            "shading": "shading[1]",
        }
    )


def get_wall_properties(geometry):
    """Return area and outward grid azimuth of one projected LoD2 polygon face.

    Coordinates must be in metres and include height. CityGML's outward ring
    winding is preserved; holes reduce area, but do not reverse the normal.
    """
    if isinstance(geometry, str):
        geometry = json.loads(geometry)
    if geometry["type"] != "Polygon":
        raise ValueError("Wall geometry must be a single Polygon face")

    normals = []
    for ring in geometry["coordinates"]:
        points = np.asarray(ring, dtype=float)
        if points.ndim != 2 or points.shape[1] != 3 or len(points) < 4 or not np.isfinite(points).all():
            raise ValueError("Wall rings must contain finite, closed 3D coordinates")
        if not np.array_equal(points[0], points[-1]):
            raise ValueError("Wall rings must be closed")
        # Translate before summing cross products to avoid cancellation at large
        # projected coordinates. The vector has magnitude twice the ring area.
        points = points - points[0]
        normals.append(np.cross(points[:-1], points[1:]).sum(axis=0))

    if not normals:
        raise ValueError("Wall face has no rings")
    normal = normals[0]
    area = (np.linalg.norm(normal) - sum(np.linalg.norm(n) for n in normals[1:])) / 2
    if area <= 0 or not math.isfinite(area) or np.linalg.norm(normal[:2]) == 0:
        raise ValueError("Wall face must have positive area and a horizontal normal component")
    orientation = math.degrees(math.atan2(normal[0], normal[1])) % 360
    return float(area), orientation


def build_window_dataframe(buildings, wall_faces=None, *, g_value=0.6, shading=0.9, frame_fraction=0.2):
    """Allocate existing window_area by wall area, or equally to N/E/S/W.

    wall_faces contains building_objectid and Polygon GeoJSON geometry. If it is
    supplied, every building with positive window area must have usable faces;
    missing orientations must not silently produce fictitious solar gains.
    """
    for name, value in (("g_value", g_value), ("shading", shading), ("frame_fraction", frame_fraction)):
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"{name} must be between 0 and 1")
    if buildings["building_objectid"].isna().any() or buildings["building_objectid"].duplicated().any():
        raise ValueError("Building IDs must be present and unique")

    walls = {}
    if wall_faces is not None:
        # Ignore faces outside the actual calculation scope (e.g. a PLZ filter).
        selected = wall_faces[wall_faces["building_objectid"].isin(buildings["building_objectid"])]
        for face in selected.itertuples(index=False):
            area, orientation = get_wall_properties(face.geometry)
            walls.setdefault(face.building_objectid, []).append((area, orientation))

    records = []
    for building in buildings.itertuples(index=False):
        area = float(building.window_area)
        if not math.isfinite(area) or area < 0:
            raise ValueError(f"Invalid window_area for building {building.building_objectid}")
        if area == 0:
            continue
        if wall_faces is None:
            faces = [(1.0, orientation) for orientation in (0.0, 90.0, 180.0, 270.0)]
        else:
            faces = walls.get(building.building_objectid, [])
            if not faces:
                raise ValueError(f"No LoD2 wall faces for building {building.building_objectid}")
            if area > sum(weight for weight, _ in faces):
                raise ValueError(f"Window area exceeds wall area for building {building.building_objectid}")
        total_weight = sum(weight for weight, _ in faces)
        for weight, orientation in faces:
            records.append(
                [
                    building.building_objectid,
                    area * weight / total_weight,
                    orientation,
                    90.0,
                    g_value,
                    shading,
                    frame_fraction,
                ]
            )

    return pd.DataFrame(records, columns=WINDOW_COLUMNS)
