import importlib.util
import sys
from pathlib import Path


MODULE_PATH = Path(__file__).parents[2] / "scripts" / "linear_heat_density_validate.py"
SPEC = importlib.util.spec_from_file_location("linear_heat_density_validate", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def _row(street_id, wkb=b"same-geometry", heat=10.0, length=20.0, density=0.5, srid=25832):
    return street_id, wkb, heat, length, density, srid


def test_compare_rows_ignores_generated_ids_when_geometry_and_values_match():
    report = MODULE.compare_rows(
        [_row("generated-local-id")],
        [_row("generated-fdw-id")],
        tolerance=1e-6,
    )

    assert report["passed"] is True
    assert report["missing_rows"] == 0
    assert report["mismatched_rows"] == 0
    assert report["id_mismatched_rows"] == 1


def test_compare_rows_reports_missing_geometry_and_value_mismatch():
    report = MODULE.compare_rows(
        [_row("local-a", b"geom-a"), _row("local-b", b"geom-b", heat=10.1)],
        [_row("fdw-a", b"geom-a", heat=11.0), _row("fdw-c", b"geom-c")],
        tolerance=1e-6,
    )

    assert report["passed"] is False
    assert report["missing_rows"] == 2
    assert report["missing_geometries"] == 2
    assert report["mismatched_rows"] == 1
