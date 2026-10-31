"""Helper functions for the baublock tool.

Builds the format parameters for the SQL scripts from the tool
configuration and logs the summary of a run.
"""

import re
from typing import Any, Dict, List, Sequence

AGS_PATTERN = re.compile(r"^\d{8}$")
SUMMARY_SQL = "SELECT metric, value FROM {output_schema}.summary WHERE gemeindeschluessel = '{ags}' ORDER BY ord"


def sql_text_array(values: Sequence[str]) -> str:
    """Convert a list of strings into a PostgreSQL text array literal.

    Args:
        values: Strings to put into the array.

    Returns:
        A literal such as ``ARRAY['a', 'b']::text[]``. Single quotes in the
        values are escaped.
    """
    quoted = ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)
    return f"ARRAY[{quoted}]::text[]"


def sql_bool(value: Any) -> str:
    """Convert a config value into a PostgreSQL boolean literal.

    Args:
        value: Boolean or string ("true", "active", "yes", ...).

    Returns:
        ``"true"`` or ``"false"``.
    """
    if isinstance(value, str):
        return "true" if value.strip().lower() in ("true", "yes", "active", "1") else "false"
    return "true" if bool(value) else "false"


def _cfg(infdb: Any, *keys: str) -> Any:
    """Read a value of this tool from the configuration file.

    Args:
        infdb: InfDB handler.
        *keys: Path below the tool name, e.g. ``"inputs", "streets", "table"``.

    Returns:
        The configured value.
    """
    return infdb.get_config_value([infdb.get_toolname(), *keys])


def build_format_params(infdb: Any, ags: str) -> Dict[str, str]:
    """Build the format parameters used by the SQL scripts.

    Args:
        infdb: InfDB handler.
        ags: Amtlicher Gemeindeschlüssel (8 digits) of the municipality.

    Returns:
        Mapping from placeholder name to SQL text.

    Raises:
        ValueError: If the AGS is not an 8-digit string.
    """
    if not ags or not AGS_PATTERN.match(ags):
        raise ValueError(f"AGS must be an 8-digit string, got: {ags!r}")

    params: Dict[str, str] = {
        "ags": ags,
        "output_schema": _cfg(infdb, "data", "output_schema"),
        "epsg": str(int(_cfg(infdb, "parameters", "epsg"))),
        # Inputs
        "gemeinde_table": _cfg(infdb, "inputs", "gemeinde", "table"),
        "gemeinde_ags_column": _cfg(infdb, "inputs", "gemeinde", "ags_column"),
        "gemeinde_geom_column": _cfg(infdb, "inputs", "gemeinde", "geom_column"),
        "streets_table": _cfg(infdb, "inputs", "streets", "table"),
        "streets_id_column": _cfg(infdb, "inputs", "streets", "id_column"),
        "streets_klasse_column": _cfg(infdb, "inputs", "streets", "klasse_column"),
        "streets_objektart_column": _cfg(infdb, "inputs", "streets", "objektart_column"),
        "streets_geom_column": _cfg(infdb, "inputs", "streets", "geom_column"),
        "landuse_table": _cfg(infdb, "inputs", "landuse", "table"),
        "landuse_class_column": _cfg(infdb, "inputs", "landuse", "class_column"),
        "landuse_geom_column": _cfg(infdb, "inputs", "landuse", "geom_column"),
        "buildings_table": _cfg(infdb, "inputs", "buildings", "table"),
        "heat_table": _cfg(infdb, "inputs", "heat", "table"),
        "heat_id_column": _cfg(infdb, "inputs", "heat", "id_column"),
        "heat_value_column": _cfg(infdb, "inputs", "heat", "value_column"),
        # Parameters
        "gap_tol_m": str(float(_cfg(infdb, "parameters", "gap_tol_m"))),
        "snap_grid_m": str(float(_cfg(infdb, "parameters", "snap_grid_m"))),
        "min_area_m2": str(float(_cfg(infdb, "parameters", "min_area_m2"))),
        "min_compactness": str(float(_cfg(infdb, "parameters", "min_compactness"))),
        "min_heated_area_m2": str(float(_cfg(infdb, "parameters", "min_heated_area_m2"))),
        "road_klasse": sql_text_array(_cfg(infdb, "parameters", "road_klasse")),
        "skip_objektart": sql_text_array(_cfg(infdb, "parameters", "skip_objektart")),
        "rail_objektart": sql_text_array(_cfg(infdb, "parameters", "rail_objektart")),
        "use_rail": sql_bool(_cfg(infdb, "parameters", "use_rail")),
        "landuse_wohnen": sql_text_array(_cfg(infdb, "parameters", "landuse_wohnen")),
        "landuse_gewerbe": sql_text_array(_cfg(infdb, "parameters", "landuse_gewerbe")),
    }
    return params


def log_summary(infdb: Any, output_schema: str, ags: str) -> List[str]:
    """Log the summary table of this AGS and check the heat balance.

    Args:
        infdb: InfDB handler.
        output_schema: Output schema of the tool.
        ags: Amtlicher Gemeindeschlüssel of the municipality.

    Returns:
        List of warning messages (empty if all checks passed).
    """
    log = infdb.get_logger()
    df = infdb.connect().get_pandas(SUMMARY_SQL.format(output_schema=output_schema, ags=ags))
    values = dict(zip(df["metric"], df["value"]))

    log.info("Summary for AGS %s:", ags)
    for metric, value in values.items():
        log.info("  %-28s %s", metric, value)

    warnings: List[str] = []

    # Polygonize check: blocks must cover the municipality without gaps or overlaps
    blocks_km2 = float(values.get("blocks_area_km2") or 0)
    gemeinde_km2 = float(values.get("gemeinde_area_km2") or 0)
    if abs(blocks_km2 - gemeinde_km2) > 0.01:
        warnings.append(f"Block area {blocks_km2} km2 differs from municipality area {gemeinde_km2} km2")

    # Heat balance: in blocks + outside blocks = total
    total = float(values.get("heat_total_gwh") or 0)
    inside = float(values.get("heat_in_blocks_gwh") or 0)
    outside = float(values.get("heat_outside_gwh") or 0)
    if abs(inside + outside - total) > 0.2:
        warnings.append(f"Heat balance mismatch: {inside} + {outside} != {total} GWh")

    for message in warnings:
        log.warning(message)
    return warnings
