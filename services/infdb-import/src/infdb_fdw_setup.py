"""
Foreign Data Wrapper (FDW) setup module for InfDB.

This module sets up PostgreSQL Foreign Data Wrapper to access
configured schemas from a remote InfDB instance without duplicating data.
"""

from pyinfdb import InfDB
from pyinfdb.source_views import configure_source_resolver, resolver_options

from pyinfdb.redaction import add_db_log_filter, redact_db_errors


def setup_fdw(infdb: InfDB) -> None:
    """
    Sets up Foreign Data Wrapper to access configured central schemas.

    This function:
    1. Enables the postgres_fdw extension
    2. Creates a foreign server pointing to the central InfDB instance
    3. Imports each configured schema into its own foreign provider schema
    4. Grants necessary permissions

    Args:
        infdb: InfDB handler instance
    """
    log = infdb.get_logger()

    # Get FDW configuration
    fdw_config = infdb.get_config_value([infdb.get_toolname(), "fdw"])
    options = resolver_options(fdw_config)
    central_host = fdw_config["central_db"]["host"]
    central_port = fdw_config["central_db"]["port"]
    central_db = fdw_config["central_db"]["db"]
    central_user = fdw_config["central_db"]["user"]
    central_password = fdw_config["central_db"]["password"]
    providers = options["providers"]
    extensions = fdw_config.get("extensions", [])
    if not isinstance(extensions, list) or any(name != "postgis" for name in extensions):
        raise ValueError("fdw.extensions currently supports only [postgis] or []")

    add_db_log_filter(log, (central_password,))
    read_only = fdw_config.get("read_only", True)

    log.info("Setting up FDW providers: %s", list(providers))
    log.info(f"Central DB: {central_host}:{central_port}/{central_db}")
    log.info(f"FDW read-only mode: {read_only}")

    # Connect to local database
    with infdb.connect() as db, redact_db_errors((central_password,)):
        server_name = "infdb_central_server"
        prepared_schemas = []
        previous_autocommit = db.conn.autocommit
        db.conn.autocommit = False

        try:
            # 1. Enable postgres_fdw extension
            log.info("Enabling postgres_fdw extension...")
            db.execute_query("CREATE EXTENSION IF NOT EXISTS postgres_fdw;")

            # 2. Create foreign server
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

            # Opt in only after confirming compatible PostGIS on both servers.
            if extensions:
                db.execute_query(f"""
                    DO $$ BEGIN
                        IF EXISTS (
                            SELECT 1 FROM pg_foreign_server s, unnest(s.srvoptions) o
                            WHERE s.srvname = '{server_name}' AND o LIKE 'extensions=%'
                        ) THEN
                            ALTER SERVER {server_name} OPTIONS (SET extensions 'postgis');
                        ELSE
                            ALTER SERVER {server_name} OPTIONS (ADD extensions 'postgis');
                        END IF;
                    END $$;
                """)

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

            for mapping in providers.values():
                foreign_schema = mapping["foreign"]
                local_schema = mapping["fdw"]
                # Recreate only the dedicated foreign schema, never the local source.
                prepared_schemas.append(local_schema)
                db.execute_query(f"DROP SCHEMA IF EXISTS {local_schema} CASCADE;")
                db.execute_query(f"CREATE SCHEMA {local_schema};")
                log.info("Importing %s into %s", foreign_schema, local_schema)
                db.execute_query(f"""
                    IMPORT FOREIGN SCHEMA {foreign_schema}
                    FROM SERVER {server_name}
                    INTO {local_schema};
                """)

                privileges = "SELECT" if read_only else "ALL PRIVILEGES"
                db.execute_query(f"""
                    GRANT USAGE ON SCHEMA {local_schema} TO PUBLIC;
                    GRANT {privileges} ON ALL TABLES IN SCHEMA {local_schema} TO PUBLIC;
                    ALTER DEFAULT PRIVILEGES IN SCHEMA {local_schema}
                    GRANT {privileges} ON TABLES TO PUBLIC;
                """)

            # Consumers resolve scoped providers on their own connection.
            configure_source_resolver(db, options)
            db.conn.commit()

            log.info("FDW setup completed successfully!")
            log.info("Foreign provider schemas: %s", prepared_schemas)

        except Exception as e:
            db.conn.rollback()
            log.error(f"FDW setup failed: {str(e)}")
            raise
        finally:
            db.conn.autocommit = previous_autocommit
