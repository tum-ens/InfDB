"""
Foreign Data Wrapper (FDW) setup module for InfDB.

This module sets up PostgreSQL Foreign Data Wrapper to access selected
schemas from a remote InfDB instance without duplicating data.
"""

import inspect
import os
from typing import Any, Dict, List, Tuple

from pyinfdb import InfDB
from pyinfdb.redaction import redact

# Try to import the specific psycopg2 FDW exception class so we can handle
# the case where the remote schema is not present. If psycopg2 isn't
# importable in the development environment, fall back to a generic base.
try:
    from psycopg2.errors import FdwSchemaNotFound
except Exception:  # pragma: no cover - defensive fallback

    class FdwSchemaNotFound(Exception):
        pass


SERVER_NAME = "infdb_central_server"
DEFAULT_REQUIRED_TABLES = {
    "opendata": (
        "building_surface",
        "building_view",
        "grid_cells",
        "basemap_verkehrslinie",
        "openmeteo_ts_data",
        "openmeteo_ts_metadata",
        "tabula_layers",
        "tabula_materials",
        "tabula_type_elements",
        "zensus_2022_bevoelkerungszahl",
        "zensus_2022_durchschn_haushaltsgroesse",
        "zensus_2022_gebaeude_baujahr_mikrozensus",
        "zensus_2022_gebaeude_typ_groesse",
    ),
    "citydb": ("feature", "property", "address"),
}


def _quote_identifier(identifier: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + str(identifier).replace('"', '""') + '"'


def _quote_literal(value: Any) -> str:
    """Return a safely quoted SQL string literal."""
    text = str(value)
    try:
        from psycopg2.extensions import adapt

        return adapt(text).getquoted().decode("utf-8")
    except ImportError:  # pragma: no cover - psycopg2 is a runtime dependency
        return "'" + text.replace("'", "''") + "'"


def _fdw_setting(config_value: Any, environment_name: str) -> Any:
    """Prefer deployment environment settings over the YAML fallback."""
    environment_value = os.getenv(environment_name)
    if environment_value is not None and environment_value.strip():
        return environment_value.strip()
    if config_value is None or str(config_value).strip().lower() in {"", "none", "null"}:
        return None
    return config_value


def _option_value(options: List[str], name: str) -> str | None:
    prefix = f"{name}="
    for option in options:
        if option.startswith(prefix):
            return option[len(prefix) :]
    return None


def _set_server_option(db: Any, server_name: str, name: str, value: str) -> None:
    """Add or replace one foreign-server option without duplicate-option errors."""
    rows = db.execute_query(
        "SELECT srvoptions FROM pg_foreign_server WHERE srvname = %s;",
        (server_name,),
    )
    if not rows:
        raise RuntimeError(f"Foreign server {server_name!r} was not created.")
    options = rows[0][0] or []
    operation = "SET" if _option_value(options, name) is not None else "ADD"
    db.execute_query(
        f"ALTER SERVER {_quote_identifier(server_name)} OPTIONS "
        f"({operation} {_quote_identifier(name)} {_quote_literal(value)});"
    )


def _supports_log_query(execute_fn: Any) -> bool:
    """Return True when execute_query accepts a log_query keyword argument."""
    try:
        params = inspect.signature(execute_fn).parameters
    except (TypeError, ValueError):
        return False
    return "log_query" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _execute_sensitive(db: Any, query: str) -> Any:
    """Execute a credential-bearing SQL statement without logging raw SQL at DEBUG."""
    if _supports_log_query(db.execute_query):
        return db.execute_query(query, log_query=False)
    return db.execute_query(query)


def _set_mapping_option(db: Any, server_name: str, name: str, value: str) -> None:
    """Add or replace one current-user mapping option."""
    rows = db.execute_query(
        """
        SELECT umoptions
        FROM pg_user_mapping
        WHERE umserver = (SELECT oid FROM pg_foreign_server WHERE srvname = %s)
          AND umuser = (SELECT usesysid FROM pg_user WHERE usename = CURRENT_USER);
        """,
        (server_name,),
    )
    if not rows:
        raise RuntimeError(f"User mapping for CURRENT_USER on {server_name!r} was not created.")
    options = rows[0][0] or []
    operation = "SET" if _option_value(options, name) is not None else "ADD"
    statement = (
        f"ALTER USER MAPPING FOR CURRENT_USER SERVER {_quote_identifier(server_name)} "
        f"OPTIONS ({operation} {_quote_identifier(name)} {_quote_literal(value)});"
    )
    if name.lower() == "password":
        _execute_sensitive(db, statement)
    else:
        db.execute_query(statement)


def _schema_is_ready(db: Any, local_schema: str, server_name: str) -> bool:
    """Return whether an existing schema contains foreign tables from server_name."""
    rows = db.execute_query(
        """
        SELECT c.relkind, s.srvname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_foreign_table ft ON ft.ftrelid = c.oid
        LEFT JOIN pg_foreign_server s ON s.oid = ft.ftserver
        WHERE n.nspname = %s;
        """,
        (local_schema,),
    )
    if not rows:
        return False
    non_foreign = [row for row in rows if row[0] != "f"]
    if non_foreign:
        raise RuntimeError(f"Schema {local_schema!r} contains non-foreign relations; refusing to replace it.")
    servers = {row[1] for row in rows if row[1] is not None}
    if servers != {server_name}:
        raise RuntimeError(f"Schema {local_schema!r} is mapped to {sorted(servers)!r}, expected {server_name!r}.")
    return True


def _missing_required_tables(db: Any, foreign_schema: str, local_schema: str) -> List[str]:
    """Return required foreign table names not yet present in local_schema."""
    required = DEFAULT_REQUIRED_TABLES.get(foreign_schema, ())
    missing: List[str] = []
    for relation in required:
        rows = db.execute_query(
            """
            SELECT 1
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_foreign_table ft ON ft.ftrelid = c.oid
            WHERE n.nspname = %s AND c.relname = %s;
            """,
            (local_schema, relation),
        )
        if not rows:
            missing.append(relation)
    return missing


def _validate_required_tables(db: Any, schema_mappings: List[Tuple[str, str]]) -> None:
    """Fail deployment when required imported relations are absent or unreadable remotely."""
    for foreign_schema, local_schema in schema_mappings:
        required = DEFAULT_REQUIRED_TABLES.get(foreign_schema, ())
        probe_relations: List[str] = []
        if required:
            missing = _missing_required_tables(db, foreign_schema, local_schema)
            if missing:
                raise RuntimeError(
                    f"FDW schema {local_schema!r} is missing required foreign tables: " + ", ".join(sorted(missing))
                )
            probe_relations = list(required)
        else:
            rows = db.execute_query(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_foreign_table ft ON ft.ftrelid = c.oid
                WHERE n.nspname = %s
                ORDER BY c.relname;
                """,
                (local_schema,),
            )
            probe_relations = [str(row[0]) for row in rows]

        for relation in probe_relations:
            try:
                # LIMIT 1 (not LIMIT 0) forces PostgreSQL to open the remote FDW cursor and check SELECT privileges.
                db.execute_query(
                    f"SELECT 1 FROM {_quote_identifier(local_schema)}.{_quote_identifier(relation)} LIMIT 1;"
                )
            except Exception as probe_err:
                raise RuntimeError(
                    f"FDW foreign table {local_schema}.{relation} is not readable from the remote server "
                    "(check remote connectivity, credentials, and schema privileges)"
                ) from probe_err


def _get_fdw_schema_mappings(fdw_config: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Return a list of (foreign_schema, local_schema) tuples.

    Supports both the legacy single-schema format and the expanded multi-schema
    format used for opendata, basedata, and citydb access.
    """
    if "schemas" in fdw_config:
        schemas = fdw_config["schemas"]
        if not isinstance(schemas, list):
            raise TypeError("FDW 'schemas' must be a list of schema mappings.")
        mappings: List[Tuple[str, str]] = []
        for schema in schemas:
            if "foreign_schema" not in schema or "local_schema" not in schema:
                raise KeyError("Each FDW schema entry must define 'foreign_schema' and 'local_schema'.")
            mappings.append((schema["foreign_schema"], schema["local_schema"]))
        return mappings

    foreign_schema = fdw_config.get("foreign_schema")
    local_schema = fdw_config.get("local_schema")
    if foreign_schema and local_schema:
        return [(foreign_schema, local_schema)]

    raise KeyError(
        "FDW configuration must include either a single 'foreign_schema'/'local_schema' or a 'schemas' list."
    )


def setup_fdw(infdb: InfDB) -> None:
    """
    Sets up Foreign Data Wrapper to access the central opendata schema.

    This function:
    1. Enables the postgres_fdw extension
    2. Creates a foreign server pointing to the central InfDB instance
    3. Creates a user mapping for the central server
    4. Imports the remote schema into the local FDW provider schema

    Args:
        infdb: InfDB handler instance
    """
    log = infdb.get_logger()

    # Get FDW configuration
    fdw_config = infdb.get_config_value([infdb.get_toolname(), "fdw"])
    central = fdw_config.get("central_db") or {}
    central_host = _fdw_setting(central.get("host"), "INFDB_FDW_CENTRAL_HOST")
    central_port = _fdw_setting(central.get("port"), "INFDB_FDW_CENTRAL_PORT")
    central_db = _fdw_setting(central.get("db"), "INFDB_FDW_CENTRAL_DB")
    central_user = _fdw_setting(central.get("user"), "INFDB_FDW_CENTRAL_USER")
    central_password = _fdw_setting(central.get("password"), "INFDB_FDW_CENTRAL_PASSWORD")
    missing = [
        name
        for name, value in (
            ("INFDB_FDW_CENTRAL_HOST", central_host),
            ("INFDB_FDW_CENTRAL_PORT", central_port),
            ("INFDB_FDW_CENTRAL_DB", central_db),
            ("INFDB_FDW_CENTRAL_USER", central_user),
            ("INFDB_FDW_CENTRAL_PASSWORD", central_password),
        )
        if value is None
    ]
    if missing:
        raise RuntimeError("FDW is active but its central connection settings are missing: " + ", ".join(missing))
    try:
        central_port = int(central_port)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("INFDB_FDW_CENTRAL_PORT must be a valid PostgreSQL port number") from exc
    if not 1 <= central_port <= 65535:
        raise RuntimeError("INFDB_FDW_CENTRAL_PORT must be between 1 and 65535")
    read_only = fdw_config.get("read_only", True)
    server_name = fdw_config.get("server_name", SERVER_NAME)
    schema_mappings = _get_fdw_schema_mappings(fdw_config)

    log.info("Setting up FDW to access remote InfDB schemas")
    log.info(f"Central DB: {central_host}:{central_port}/{central_db}")
    log.info(f"FDW read-only mode: {read_only}")
    log.info(f"Remote schemas to map: {[remote for remote, _ in schema_mappings]}")

    # Connect to local database
    with infdb.connect() as db:
        try:
            # 1. Enable postgres_fdw extension
            log.info("Enabling postgres_fdw extension...")
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgis;")
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgres_fdw;")

            # 2. Create foreign server
            log.info(f"Creating foreign server '{server_name}'...")
            existing_server = db.execute_query(
                "SELECT 1 FROM pg_foreign_server WHERE srvname = %s;",
                (server_name,),
            )
            if not existing_server:
                # postgres_fdw server options are string values; psycopg2
                # adapts an integer to bare SQL numeric syntax, invalid here.
                create_server_sql = f"""
                CREATE SERVER {_quote_identifier(server_name)}
                FOREIGN DATA WRAPPER postgres_fdw
                OPTIONS (
                    host {_quote_literal(central_host)},
                    port {_quote_literal(str(central_port))},
                    dbname {_quote_literal(central_db)}
                );
                """
                db.execute_query(create_server_sql)
            _set_server_option(db, server_name, "host", str(central_host))
            _set_server_option(db, server_name, "port", str(central_port))
            _set_server_option(db, server_name, "dbname", str(central_db))

            # Enable remote PostGIS pushdown metadata so postgres_fdw can safely
            # send spatial work to the remote server instead of fetching all rows.
            # This does not create the extension locally; it only tells the planner
            # that the remote server has PostGIS available for pushdown.
            # (Note: 'extensions' option requires PostgreSQL >= 14)
            log.info("Declaring remote PostGIS support for FDW pushdown...")
            try:
                _set_server_option(db, server_name, "extensions", "postgis")
            except Exception as e:
                if "option" in str(e).lower() and "extensions" in str(e).lower():
                    log.warning(
                        "PostgreSQL version does not support FDW 'extensions' option (requires >= 14); "
                        "PostGIS pushdown may not work optimally."
                    )
                else:
                    raise

            # 3. Create user mapping
            log.info("Creating user mapping for foreign server...")
            mapping_exists = db.execute_query(
                """
                SELECT 1 FROM pg_user_mapping
                WHERE umserver = (SELECT oid FROM pg_foreign_server WHERE srvname = %s)
                  AND umuser = (SELECT usesysid FROM pg_user WHERE usename = CURRENT_USER);
                """,
                (server_name,),
            )
            if not mapping_exists:
                create_mapping_sql = f"""
                CREATE USER MAPPING FOR CURRENT_USER
                SERVER {_quote_identifier(server_name)}
                OPTIONS (
                    user {_quote_literal(central_user)},
                    password {_quote_literal(central_password)}
                );
                """
                _execute_sensitive(db, create_mapping_sql)
            _set_mapping_option(db, server_name, "user", str(central_user))
            _set_mapping_option(db, server_name, "password", str(central_password))

            # 4. Create each mapped local schema without destroying production objects
            for foreign_schema, local_schema in schema_mappings:
                log.info(f"Preparing foreign schema '{local_schema}' mapping to remote '{foreign_schema}'...")
                db.execute_query(f"CREATE SCHEMA IF NOT EXISTS {_quote_identifier(local_schema)};")
                if _schema_is_ready(db, local_schema, server_name):
                    missing_tables = _missing_required_tables(db, foreign_schema, local_schema)
                    if not missing_tables:
                        log.info(
                            f"Foreign schema '{local_schema}' already exists and is mapped to "
                            f"'{server_name}'; keeping it."
                        )
                        continue
                    log.info(
                        f"Foreign schema '{local_schema}' is missing required tables {missing_tables}; "
                        "importing missing foreign tables..."
                    )
                    limit_list = ", ".join(_quote_identifier(name) for name in missing_tables)
                    db.execute_query(
                        f"IMPORT FOREIGN SCHEMA {_quote_identifier(foreign_schema)} "
                        f"LIMIT TO ({limit_list}) "
                        f"FROM SERVER {_quote_identifier(server_name)} "
                        f"INTO {_quote_identifier(local_schema)};"
                    )
                    privileges = "SELECT" if read_only else "ALL PRIVILEGES"
                    current_user = db.execute_query("SELECT CURRENT_USER;")[0][0]
                    db.execute_query(
                        f"GRANT {privileges} ON ALL TABLES IN SCHEMA {_quote_identifier(local_schema)} "
                        f"TO {_quote_identifier(current_user)};"
                    )
                    continue

                # 5. Import the remote schema into the local FDW provider schema
                log.info(f"Importing foreign schema '{foreign_schema}' into local schema '{local_schema}'...")
                import_schema_sql = f"""
                    IMPORT FOREIGN SCHEMA {_quote_identifier(foreign_schema)}
                    FROM SERVER {_quote_identifier(server_name)}
                    INTO {_quote_identifier(local_schema)};
                """
                try:
                    db.execute_query(import_schema_sql)
                except Exception as import_err:
                    # Fail fast with a clear error if the required remote schema
                    # does not exist on the central server.
                    if (
                        isinstance(import_err, FdwSchemaNotFound)
                        or import_err.__class__.__name__ == "FdwSchemaNotFound"
                    ):
                        log.error(f"Remote schema '{foreign_schema}' not found on central server; failing FDW setup.")
                        raise RuntimeError(f"Required remote schema {foreign_schema!r} does not exist.") from import_err
                    raise import_err
                # 6. Grant permissions on the provider schema
                log.info("Granting permissions on foreign schema...")
                privileges = "SELECT" if read_only else "ALL PRIVILEGES"
                current_user = db.execute_query("SELECT CURRENT_USER;")[0][0]
                grant_sql = f"""
                    GRANT USAGE ON SCHEMA {_quote_identifier(local_schema)}
                      TO {_quote_identifier(current_user)};
                    GRANT {privileges} ON ALL TABLES IN SCHEMA {_quote_identifier(local_schema)}
                      TO {_quote_identifier(current_user)};
                """
                db.execute_query(grant_sql)

                log.info(f"You can now access the central {foreign_schema} schema via: {local_schema}.table_name")

            _validate_required_tables(db, schema_mappings)
            log.info("FDW setup completed successfully!")
            log.info("Example: SELECT * FROM opendata_fdw.buildings;")

        except Exception as e:
            safe_error = redact(str(e), [str(central_password)])
            log.error(f"FDW setup failed: {safe_error}")
            # Do not destroy production schemas, mappings, or servers on failure.
            log.error("FDW setup failed; existing production objects were left intact.")
            raise RuntimeError(f"FDW setup failed: {safe_error}") from None
