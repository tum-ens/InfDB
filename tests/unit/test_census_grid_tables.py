"""Regression tests for unified Zensus grid-cell tables (!123)."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UTILS_PY = REPO_ROOT / "services" / "infdb-import" / "src" / "utils.py"
CENSUS_PY = REPO_ROOT / "services" / "infdb-import" / "src" / "census2022_2011.py"
PREPARE_GRID_SQL = REPO_ROOT / "tools" / "infdb-basedata-buildings" / "sql" / "buildings_sql" / "06_prepare_grid.sql"
CONSTRUCTION_YEAR_SQL = (
    REPO_ROOT / "tools" / "infdb-basedata-buildings" / "sql" / "buildings_sql" / "09_fill_construction_year.sql"
)
MIXED_USE_SQL = REPO_ROOT / "tools" / "infdb-basedata-buildings" / "sql" / "buildings_sql" / "06_z_fill_mixed_use.sql"


def test_fast_copy_points_csv_builds_valid_where_and_cleans_staging2() -> None:
    src = UTILS_PY.read_text(encoding="utf-8")
    assert 'else f"WHERE gc.resolution_meters = {resolution_meters}"' in src
    assert 'DROP TABLE IF EXISTS "{schema}"."{staging}_2" CASCADE;' in src
    assert 'CREATE INDEX IF NOT EXISTS "{table_name}_mp_idx"' in src


def test_census_sql_uses_unified_2022_tables_and_preserves_2011_pivot() -> None:
    census_src = CENSUS_PY.read_text(encoding="utf-8")
    assert "pivot_table_name = f\"{prefix}_{dataset['year']}_{res_label}_{dataset['table_name']}\"" in census_src
    assert "table_name = f\"{prefix}_{dataset['year']}_{dataset['table_name']}\"" in census_src

    prepare_sql = PREPARE_GRID_SQL.read_text(encoding="utf-8")
    assert "zensus_2022_100m_" not in prepare_sql
    assert "zensus_2022_bevoelkerungszahl" in prepare_sql
    assert "resolution_meters = 100" in prepare_sql

    cy_sql = CONSTRUCTION_YEAR_SQL.read_text(encoding="utf-8")
    assert "zensus_2022_100m_" not in cy_sql
    assert "zensus_2022_gebaeude_baujahr_mikrozensus" in cy_sql
    assert "z.resolution_meters = 100" in cy_sql

    mixed_sql = MIXED_USE_SQL.read_text(encoding="utf-8")
    assert "zensus_2011_100m_gebaeude_art" in mixed_sql
