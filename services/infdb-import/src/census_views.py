"""Materialized polygon views of the existing per-resolution census tables."""

from pathlib import Path

CELL_SIZES = {"100m": 100, "1km": 1000, "10km": 10000}
SQL_PATH = Path(__file__).resolve().parents[1] / "sql" / "census_cells.sql"


def _identifier(name):
    """Quote identifiers without PostgreSQL silently truncating generated names."""
    if not name or "\x00" in name or len(name.encode("utf-8")) > 63:
        raise ValueError(f"Invalid PostgreSQL identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def view_parameters(schema, table_name, columns, resolution, epsg):
    """Keep all CSV attributes; replace the imported point by a cell polygon."""
    if resolution not in CELL_SIZES:
        raise ValueError(f"Unsupported census resolution: {resolution}")
    epsg = int(epsg)
    if epsg <= 0:
        raise ValueError("A positive target EPSG code is required")
    x_col, y_col = f"x_mp_{resolution}", f"y_mp_{resolution}"
    if x_col not in columns or y_col not in columns:
        raise ValueError(f"Missing census midpoint columns: {x_col}, {y_col}")
    view_name = f"{table_name}_cells"
    return {
        "source": f"{_identifier(schema)}.{_identifier(table_name)}",
        "view": f"{_identifier(schema)}.{_identifier(view_name)}",
        "index": _identifier(f"{view_name}_gix"),
        "columns": ", ".join(_identifier(column) for column in columns if column != "geom"),
        "x_col": _identifier(x_col),
        "y_col": _identifier(y_col),
        "half_size": CELL_SIZES[resolution] // 2,
        "epsg": epsg,
    }


def create_cell_view(infdb, schema, table_name, resolution, epsg):
    """Create/index/refresh after COPY; a replaced source drops its view via CASCADE."""
    with infdb.connect() as db:
        rows = db.execute_query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position;",
            (schema, table_name),
        )
        params = view_parameters(schema, table_name, [row[0] for row in rows], resolution, epsg)
        db.execute_sql_file(str(SQL_PATH), params)
