"""
Foreign Data Wrapper (FDW) setup module for InfDB.

This module sets up PostgreSQL Foreign Data Wrapper to access the central
opendata schema from a remote InfDB instance without duplicating data.
"""

import os
import re
from typing import Any, Dict, List, Optional

from pyinfdb import InfDB

SERVER_NAME = "infdb_central_server"

# Environment variable read when the config leaves central_db.password empty.
PASSWORD_ENV = "FDW_CENTRAL_DB_PASSWORD"

# postgres_fdw server options applied when the config has no "server_options" block.
# extensions 'postgis': PostGIS functions and operators in WHERE clauses and joins between
#   foreign tables of this server are evaluated on the central server. Without it, every
#   spatial filter transfers the whole foreign table.
# fetch_size '10000': rows per round trip (postgres_fdw default: 100). Matters as soon as
#   the central server is a few milliseconds away.
# See docs/mkdocs/docs/development/fdw-performance.md for the measurements.
DEFAULT_SERVER_OPTIONS: Dict[str, str] = {"extensions": "postgis", "fetch_size": "10000"}

_OPTION_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


def _quote_identifier(identifier: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + str(identifier).replace('"', '""') + '"'


def _quote_literal(value: Any) -> str:
    """Quote a PostgreSQL string literal as an escape string (E'...').

    Backslashes are doubled too, so the result does not depend on standard_conforming_strings.
    """
    return "E'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _option_list(options: Dict[str, str], action: Optional[Dict[str, str]] = None) -> str:
    """Render postgres_fdw options as `name 'value', ...`, optionally prefixed with ADD/SET."""
    parts = []
    for name, value in options.items():
        if not _OPTION_NAME.match(name):
            raise ValueError(f"Invalid FDW option name: {name!r}")
        prefix = f"{action[name]} " if action else ""
        parts.append(f"{prefix}{name} {_quote_literal(value)}")
    return ", ".join(parts)


def _parse_options(raw: Optional[List[str]]) -> Dict[str, str]:
    """Parse PostgreSQL option arrays (`{"host=x","port=5432"}`) into a dict."""
    return dict(option.split("=", 1) for option in (raw or []))


def _resolve_password(central_db: Dict[str, Any]) -> str:
    """Return the central DB password from the config, or from the environment if it is empty."""
    password = central_db.get("password")
    if password not in (None, "", "None"):
        return str(password)
    password = os.getenv(PASSWORD_ENV)
    if not password:
        raise ValueError(
            f"No password for the central InfDB: set infdb-import.fdw.central_db.password "
            f"or the environment variable {PASSWORD_ENV} (e.g. in .env)."
        )
    return password


def _resolve_server_options(fdw_config: Dict[str, Any]) -> Dict[str, str]:
    """Return the postgres_fdw server options from the config, with defaults for older configs."""
    options = fdw_config.get("server_options")
    if options is None:
        return dict(DEFAULT_SERVER_OPTIONS)
    if not isinstance(options, dict):
        raise TypeError("infdb-import.fdw.server_options must be a mapping of option name to value.")
    return {str(name): str(value) for name, value in options.items()}


def _sync_server(db, log, desired: Dict[str, str]) -> None:
    """Create the foreign server, or bring the options of an existing one up to date.

    CREATE SERVER IF NOT EXISTS alone would keep an old host or port after the config changed.
    The default options (extensions, fetch_size) are dropped from the server when the configured
    server_options leave them out; other options set on the server by hand are left untouched.
    """
    rows = db.execute_query("SELECT srvoptions FROM pg_foreign_server WHERE srvname = %s;", (SERVER_NAME,))
    if not rows:
        log.info(f"Creating foreign server '{SERVER_NAME}' with options {sorted(desired)}...")
        db.execute_query(
            f"CREATE SERVER {_quote_identifier(SERVER_NAME)} FOREIGN DATA WRAPPER postgres_fdw "
            f"OPTIONS ({_option_list(desired)});"
        )
        return

    current = _parse_options(rows[0][0])
    changed = {name: value for name, value in desired.items() if current.get(name) != value}
    dropped = sorted(name for name in DEFAULT_SERVER_OPTIONS if name in current and name not in desired)
    if not changed and not dropped:
        log.info(f"Foreign server '{SERVER_NAME}' is up to date.")
        return
    action = {name: ("SET" if name in current else "ADD") for name in changed}
    parts = [_option_list(changed, action)] if changed else []
    parts += [f"DROP {name}" for name in dropped]
    log.info(f"Updating options {sorted(changed)}, dropping {dropped} of foreign server '{SERVER_NAME}'...")
    db.execute_query(f"ALTER SERVER {_quote_identifier(SERVER_NAME)} OPTIONS ({', '.join(parts)});")


def _sync_user_mapping(db, log, user: str, password: str) -> None:
    """Create the user mapping for the current user, or update its credentials.

    The statement contains the password, so it goes to the cursor directly: InfdbClient.execute_query
    would write it to the debug log.
    """
    rows = db.execute_query(
        "SELECT umoptions FROM pg_user_mappings WHERE srvname = %s AND usename = current_user;",
        (SERVER_NAME,),
    )
    credentials = {"user": user, "password": password}
    if not rows:
        log.info("Creating user mapping for foreign server...")
        statement = (
            f"CREATE USER MAPPING FOR CURRENT_USER SERVER {_quote_identifier(SERVER_NAME)} "
            f"OPTIONS ({_option_list(credentials)});"
        )
    else:
        current = _parse_options(rows[0][0])
        action = {name: ("SET" if name in current else "ADD") for name in credentials}
        log.info("Updating user mapping for foreign server...")
        statement = (
            f"ALTER USER MAPPING FOR CURRENT_USER SERVER {_quote_identifier(SERVER_NAME)} "
            f"OPTIONS ({_option_list(credentials, action)});"
        )
    try:
        db.cur.execute(statement)
    except Exception as e:
        # Database errors can quote the statement (e.g. "LINE 1: ..."), which contains the password.
        raise RuntimeError(
            f"Creating or updating the FDW user mapping failed ({type(e).__name__}, "
            f"SQLSTATE {getattr(e, 'pgcode', None)})"
        ) from None


def setup_fdw(infdb: InfDB) -> None:
    """
    Sets up Foreign Data Wrapper to access the central opendata schema.

    This function:
    1. Enables the postgres_fdw extension
    2. Creates the foreign server or updates its options (host, port, dbname, server_options)
    3. Creates or updates the user mapping
    4. Imports the remote schema into a freshly created local schema
    5. Grants necessary permissions

    Running it again after a config change updates the server and the user mapping in place.
    All steps run in one transaction: if a step fails, the database keeps the state from before
    the run, including a previously working server, user mapping and local schema.

    Args:
        infdb: InfDB handler instance
    """
    log = infdb.get_logger()

    # Get FDW configuration
    fdw_config = infdb.get_config_value([infdb.get_toolname(), "fdw"])
    central_db_config = fdw_config["central_db"]
    central_host = central_db_config["host"]
    central_port = central_db_config["port"]
    central_db = central_db_config["db"]
    central_user = central_db_config["user"]
    central_password = _resolve_password(central_db_config)
    foreign_schema = fdw_config["foreign_schema"]
    local_schema = fdw_config["local_schema"]
    read_only = fdw_config.get("read_only", True)
    server_options = {
        "host": str(central_host),
        "port": str(central_port),
        "dbname": str(central_db),
        **_resolve_server_options(fdw_config),
    }

    log.info(f"Setting up FDW to access '{foreign_schema}' schema from central InfDB instance")
    log.info(f"Central DB: {central_host}:{central_port}/{central_db}")
    log.info(f"FDW read-only mode: {read_only}")

    local = _quote_identifier(local_schema)

    # Connect to local database
    with infdb.connect() as db:
        db.execute_query("BEGIN;")
        try:
            # 1. Enable postgres_fdw extension
            log.info("Enabling postgres_fdw extension...")
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgres_fdw;")

            # 2. Create or update foreign server
            _sync_server(db, log, server_options)

            # 3. Create or update user mapping
            _sync_user_mapping(db, log, str(central_user), central_password)

            # 4. Drop and recreate foreign schema (ensures clean import)
            log.info(f"Preparing foreign schema '{local_schema}' mapping to remote '{foreign_schema}'...")
            db.execute_query(f"DROP SCHEMA IF EXISTS {local} CASCADE;")
            db.execute_query(f"CREATE SCHEMA {local};")

            # 5. Import foreign schema
            log.info(f"Importing foreign schema '{foreign_schema}' into local schema '{local_schema}'...")
            db.execute_query(
                f"IMPORT FOREIGN SCHEMA {_quote_identifier(foreign_schema)} "
                f"FROM SERVER {_quote_identifier(SERVER_NAME)} INTO {local};"
            )

            # 6. Grant permissions
            log.info("Granting permissions on foreign schema...")
            privileges = "SELECT" if read_only else "ALL PRIVILEGES"
            db.execute_query(
                f"""
                GRANT USAGE ON SCHEMA {local} TO PUBLIC;
                GRANT {privileges} ON ALL TABLES IN SCHEMA {local} TO PUBLIC;
                ALTER DEFAULT PRIVILEGES IN SCHEMA {local}
                GRANT {privileges} ON TABLES TO PUBLIC;
                """
            )

            db.execute_query("COMMIT;")
            log.info("FDW setup completed successfully!")
            log.info(f"You can now access the central opendata schema via: {local_schema}.table_name")
            log.info(f"Example: SELECT * FROM {local_schema}.buildings;")

        except Exception as e:
            log.error(f"FDW setup failed: {str(e)}")
            try:
                db.execute_query("ROLLBACK;")
                log.info("Rolled back the FDW setup; the previous state is kept")
            except Exception as rollback_error:
                log.error(f"Rollback failed: {str(rollback_error)}")
            raise
