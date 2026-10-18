"""
Foreign Data Wrapper (FDW) setup module for InfDB.

This module sets up PostgreSQL Foreign Data Wrapper to access selected
schemas from a remote InfDB instance without duplicating data.
"""

from typing import Any, Dict, List, Tuple

from pyinfdb import InfDB

# Try to import the specific psycopg2 FDW exception class so we can handle
# the case where the remote schema is not present. If psycopg2 isn't
# importable in the development environment, fall back to a generic base.
try:
    from psycopg2.errors import FdwSchemaNotFound
except Exception:  # pragma: no cover - defensive fallback
    class FdwSchemaNotFound(Exception):
        pass


SERVER_NAME = "infdb_central_server"


def _quote_identifier(identifier: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + str(identifier).replace('"', '""') + '"'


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

    raise KeyError("FDW configuration must include either a single 'foreign_schema'/'local_schema' or a 'schemas' list.")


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
    central_host = fdw_config["central_db"]["host"]
    central_port = fdw_config["central_db"]["port"]
    central_db = fdw_config["central_db"]["db"]
    central_user = fdw_config["central_db"]["user"]
    central_password = fdw_config["central_db"]["password"]
    read_only = fdw_config.get("read_only", True)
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
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgres_fdw;")

            # 2. Create foreign server
            server_name = SERVER_NAME
            log.info(f"Creating foreign server '{server_name}'...")
            create_server_sql = f"""
                CREATE SERVER IF NOT EXISTS {server_name}
                FOREIGN DATA WRAPPER postgres_fdw
                OPTIONS (
                    host '{central_host}',
                    port '{central_port}',
                    dbname '{central_db}'
                );
            """
            db.execute_query(create_server_sql)

            # Enable remote PostGIS pushdown metadata so postgres_fdw can safely
            # send spatial work to the remote server instead of fetching all rows.
            # This does not create the extension locally; it only tells the planner
            # that the remote server has PostGIS available for pushdown.
            # (Note: 'extensions' option requires PostgreSQL >= 14)
            log.info("Declaring remote PostGIS support for FDW pushdown...")
            try:
                db.execute_query(f"ALTER SERVER {server_name} OPTIONS (ADD extensions 'postgis');")
            except Exception as e:
                if "option" in str(e).lower() and "extensions" in str(e).lower():
                    log.warning("PostgreSQL version does not support FDW 'extensions' option (requires >= 14); PostGIS pushdown may not work optimally.")
                else:
                    raise

            # 3. Create user mapping
            log.info("Creating user mapping for foreign server...")
            create_mapping_sql = f"""
                CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER
                SERVER {server_name}
                OPTIONS (
                    user '{central_user}',
                    password '{central_password}'
                );
            """
            db.execute_query(create_mapping_sql)

            # 4. Drop and recreate each mapped local schema
            for foreign_schema, local_schema in schema_mappings:
                log.info(f"Preparing foreign schema '{local_schema}' mapping to remote '{foreign_schema}'...")
                db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(local_schema)} CASCADE;")
                db.execute_query(f"CREATE SCHEMA {_quote_identifier(local_schema)};")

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
                    # If the remote schema does not exist on the central server,
                    # IMPORT FOREIGN SCHEMA will raise an FDW schema-not-found error.
                    # Handle that case specially so the import process can continue
                    # in local-only setups. Re-raise other unexpected errors.
                    if isinstance(import_err, FdwSchemaNotFound) or import_err.__class__.__name__ == 'FdwSchemaNotFound':
                        log.warning(f"Remote schema '{foreign_schema}' not found on central server; skipping FDW import.")
                        # Clean up what we created so far and return without raising
                        try:
                            db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(local_schema)} CASCADE;")
                            db.execute_query(f"DROP USER MAPPING IF EXISTS FOR CURRENT_USER SERVER {server_name};")
                            db.execute_query(f"DROP SERVER IF EXISTS {server_name};")
                            log.info("Cleaned up partial FDW setup after missing remote schema")
                        except Exception as cleanup_err:
                            log.error(f"Cleanup after missing remote schema failed: {str(cleanup_err)}")
                        return
                    raise import_err
                # 6. Grant permissions on the provider schema
                log.info("Granting permissions on foreign schema...")
                privileges = "SELECT" if read_only else "ALL PRIVILEGES"
                grant_sql = f"""
                    GRANT USAGE ON SCHEMA {_quote_identifier(local_schema)} TO PUBLIC;
                    GRANT {privileges} ON ALL TABLES IN SCHEMA {_quote_identifier(local_schema)} TO PUBLIC;
                """
                db.execute_query(grant_sql)

                log.info(f"You can now access the central {foreign_schema} schema via: {local_schema}.table_name")

            log.info("FDW setup completed successfully!")
            log.info("Example: SELECT * FROM opendata_fdw.buildings;")

        except Exception as e:
            log.error(f"FDW setup failed: {str(e)}")
            # Clean up on failure
            try:
                for _, local_schema in schema_mappings:
                    db.execute_query(f"DROP SCHEMA IF EXISTS {_quote_identifier(local_schema)} CASCADE;")
                db.execute_query(f"DROP USER MAPPING IF EXISTS FOR CURRENT_USER SERVER {server_name};")
                db.execute_query(f"DROP SERVER IF EXISTS {server_name};")
                log.info("Cleaned up failed FDW setup")
            except Exception as cleanup_error:
                log.error(f"Cleanup failed: {str(cleanup_error)}")
            raise e
