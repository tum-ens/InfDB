"""
Main entry point for the infdb-basedata-ways tool.
Handles InfDB initialization, database connection, logging, and demo execution.
"""

# Import packages
import os

from pyinfdb import InfDB, provider_resolver


def _select_basemap_schema(db, input_schemas, default_schema: str, scope=None) -> str:
    """Select the basemap_verkehrslinie schema matching pyinfdb SQL provider resolution."""
    relation = "basemap_verkehrslinie"
    if scope and hasattr(db, "resolve_providers"):
        try:
            plan = db.resolve_providers(relation, scope, input_schemas)
        except Exception:
            plan = None
        if plan and plan.get("mode") != "legacy":
            decisions = plan.get("decisions") or []
            if plan.get("mode") == "single" and decisions and decisions[0].get("schema"):
                return str(decisions[0]["schema"])
            per_ags = plan.get("per_ags") or {}
            chosen_schemas = [sch for sch in per_ags.values() if sch]
            if chosen_schemas:
                return str(chosen_schemas[0])
            for decision in decisions:
                if decision.get("schema") and decision.get("covers"):
                    return str(decision["schema"])
    resolved = db.resolve_relation_schemas([relation], input_schemas) or {}
    return str(resolved.get(relation) or default_schema)


def _resolve_basemap_fid_column(db, input_schemas, default_schema: str, scope=None) -> str:
    """Return the FID column of basemap_verkehrslinie ('ogc_fid' preferred, else 'fid')."""
    schema = _select_basemap_schema(db, input_schemas, default_schema, scope=scope)
    rows = db.execute_query(
        """
        SELECT
            TRUE AS rel_exists,
            a.attname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_attribute a
               ON a.attrelid = c.oid
              AND a.attnum > 0
              AND NOT a.attisdropped
              AND a.attname IN ('ogc_fid', 'fid')
        WHERE n.nspname = %s
          AND c.relname = %s
          AND c.relkind IN ('r', 'p', 'f', 'v', 'm')
        """,
        (schema, "basemap_verkehrslinie"),
    )
    if not rows:
        raise RuntimeError(f"Relation {schema}.basemap_verkehrslinie not found")
    found = {row[1] for row in rows if len(row) >= 2 and row[1]}
    for candidate in ("ogc_fid", "fid"):
        if candidate in found:
            return candidate
    raise RuntimeError(f"{schema}.basemap_verkehrslinie has neither an 'ogc_fid' nor a 'fid' column")


def _sql_quote(s: str) -> str:
    # SQL single-quote escaping
    return "'" + str(s).replace("'", "''") + "'"


def _sql_in_tuple(values) -> str:
    """
    Returns a SQL tuple like ('a','b','c').
    If empty -> (NULL) (but we also pass an enabled flag to avoid using it)
    """
    values = list(values or [])
    if not values:
        return "(NULL)"
    return "(" + ",".join(_sql_quote(v) for v in values) + ")"


def _build_objektart_conditions(klasse_objektart_filter: dict) -> str:
    """
    Build SQL OR conditions:
      (klasse='Bundesstraße' AND objektart IN ('Strassenachse','Fahrbahnachse'))
      OR (klasse='Bundesautobahn' AND objektart IN ('Strassenachse'))
    If empty -> FALSE
    """
    if not klasse_objektart_filter:
        return "FALSE"

    parts = []
    for klasse, allowed_objektarten in klasse_objektart_filter.items():
        in_list = _sql_in_tuple(allowed_objektarten)
        parts.append(f"(klasse={_sql_quote(klasse)} AND objektart IN {in_list})")
    return " OR ".join(parts)


def main():
    """
    Initializes InfDB handler, sets up logging, connects to the database,
    and runs the demo function. Handles exceptions and logs errors.
    """

    # Initialize InfDB handler
    infdb = InfDB(tool_name="infdb-basedata-ways", config_path="configs/config-infdb-basedata-ways.yml")

    # Start message
    log = infdb.get_logger()
    log.info(f"Starting {infdb.get_toolname()} tool")

    ags = infdb.get_env_variable("AGS")
    log.info("AGS environment variable: %s", ags)

    try:
        tool = infdb.get_toolname()
        # ===========================================================
        # Start your added sql scripts in folder "sql"
        # ===========================================================
        log.info("Running SQL scripts ...")

        input_schema = os.getenv("INFDB_INPUT_SCHEMA") or infdb.get_config_value([tool, "data", "input_schema"])
        output_schema = infdb.get_config_value([tool, "data", "output_schema"])
        input_schemas_env = os.getenv("INFDB_INPUT_SCHEMAS")
        input_schemas = (
            [item.strip() for item in input_schemas_env.split(",") if item.strip()]
            if input_schemas_env
            else infdb.get_config_value([tool, "data", "input_schemas"])
        )
        if not input_schemas:
            input_schemas = [input_schema]
        elif isinstance(input_schemas, str):
            input_schemas = [input_schemas]

        epsg = infdb.get_config_value([tool, "hosts", "postgres", "epsg"])
        if epsg is None:
            # fallback: many German datasets use EPSG:25832 (ETRS89 / UTM zone 32N)
            epsg = 3035

        klasse_filter = infdb.get_config_value([tool, "data", "klasse_filter"]) or []
        klasse_objektart_filter = infdb.get_config_value([tool, "data", "klasse_objektart_filter"]) or {}

        klasse_filter_enabled = bool(klasse_filter)
        objektart_filter_enabled = bool(klasse_objektart_filter)

        classes_with_obj_filter = list(klasse_objektart_filter.keys())

        format_params = {
            "ags": ags,
            "input_schema": input_schema,
            "citydb_schema": os.getenv("INFDB_CITYDB_SCHEMA", "citydb"),
            "input_schemas": input_schemas,
            "scope": {"ags": [ags]} if ags else None,
            "output_schema": output_schema,
            "use_address_information": str(infdb.get_config_value([tool, "data", "use_address_information"])).lower(),
            "apply_length_filter": str(infdb.get_config_value([tool, "data", "apply_length_filter"])).lower(),
            "apply_loop_filter": str(infdb.get_config_value([tool, "data", "apply_loop_filter"])).lower(),
            "apply_isolated_filter": str(infdb.get_config_value([tool, "data", "apply_isolated_filter"])).lower(),
            "min_length_meter": infdb.get_config_value([tool, "data", "min_length_meter"]),
            "epsg": epsg,
            # NEW: Step 1 filter params
            "klasse_filter_enabled": str(klasse_filter_enabled).lower(),  # 'true' / 'false'
            "klasse_filter_tuple": _sql_in_tuple(klasse_filter),
            "objektart_filter_enabled": str(objektart_filter_enabled).lower(),  # 'true' / 'false'
            "classes_with_obj_filter_tuple": _sql_in_tuple(classes_with_obj_filter),
            "objektart_filter_conditions": _build_objektart_conditions(klasse_objektart_filter),
            "tool_name": infdb.get_toolname(),
            "process_id": os.getpid(),
        }
        log.info("Input schema priority: %s", input_schemas)
        log.info("Running SQL scripts ...")
        SQL_DIR = os.path.join("sql")
        # execute SQL files
        with infdb.connect() as db:
            format_params["basemap_fid_column"] = _resolve_basemap_fid_column(
                db, input_schemas, input_schema, scope=format_params["scope"]
            )
            db.execute_sql_files(SQL_DIR, format_params=format_params)
            # refresh coverage metadata (skipped cleanly for restricted roles)
            provider_resolver.try_refresh_coverage_metadata(db, input_schemas, log)

            # Run read-only data-quality checks for this AGS and log the outcome.
            # Read-only; runs only with SILENT_CHECKS=on and then fails the run on an error check.
            from checks.run_checks import run_checks

            run_checks(db, format_params, log)

        # ===========================================================
        # Demonstrate database querying - remove or comment out if not needed
        # ===========================================================

        infdb.stop_logger()

    except Exception as e:
        log.error(f"Something went wrong: {str(e)}")
        infdb.stop_logger()
        raise e


if __name__ == "__main__":
    main()
