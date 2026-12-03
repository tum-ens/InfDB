"""Optional FDW and tool logins of infdb-db (#166) stay off unless switched on.

The switch test runs the init script with a fake psql. The privilege tests run the
real init script inside a disposable PostGIS container; they are skipped unless
INFDB_TEST_POSTGIS_DSN (see postgis_scratch.py) and INFDB_TEST_POSTGIS_CONTAINER
(the name of that server's Docker container) are set.
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import psycopg2
from psycopg2.extensions import make_dsn, parse_dsn

sys.path.insert(0, str(Path(__file__).resolve().parent))
from postgis_scratch import DSN, connect, execute, query, scratch_database  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DB_SERVICE = ROOT / "services" / "infdb-db"
CONTAINER = os.environ.get("INFDB_TEST_POSTGIS_CONTAINER")

FAKE_PSQL = """#!/bin/sh
echo "$@" > "$PSQL_CALLS"
"""


class InitScriptSwitchTest(unittest.TestCase):
    def run_script(self, **env):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "psql"
            fake.write_text(FAKE_PSQL)
            fake.chmod(0o755)
            calls = Path(tmp) / "calls"
            run_env = {
                "PATH": f"{tmp}:{os.environ['PATH']}",
                "PSQL_CALLS": str(calls),
                "POSTGRES_USER": "infdb_user",
                "POSTGRES_DB": "infdb",
                **env,
            }
            result = subprocess.run(
                ["bash", str(DB_SERVICE / "030_init-roles.sh")], env=run_env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return calls.read_text() if calls.exists() else None

    def test_roles_are_off_by_default(self):
        self.assertIsNone(self.run_script(SERVICES_POSTGRES_TOOL_USER="tool", SERVICES_POSTGRES_TOOL_PASSWORD="pw"))
        self.assertIsNone(self.run_script(SERVICES_POSTGRES_ROLES_ENABLED="false"))

    def test_switch_runs_the_role_sql_without_passwords_on_the_command_line(self):
        calls = self.run_script(
            SERVICES_POSTGRES_ROLES_ENABLED="true",
            SERVICES_POSTGRES_TOOL_USER="tool",
            SERVICES_POSTGRES_TOOL_PASSWORD="secret-pw",
        )
        self.assertIn("sql/roles.sql", calls)
        self.assertIn("ON_ERROR_STOP=1", calls)
        self.assertNotIn("secret-pw", calls)

    def test_compose_passes_the_switch_with_default_off(self):
        compose = (DB_SERVICE / "compose.yml").read_text()
        self.assertIn("SERVICES_POSTGRES_ROLES_ENABLED: ${SERVICES_POSTGRES_ROLES_ENABLED:-false}", compose)
        self.assertIn("SERVICES_POSTGRES_FDW_SCHEMAS: ${SERVICES_POSTGRES_FDW_SCHEMAS:-}", compose)
        self.assertIn("SERVICES_POSTGRES_ROLES_ENABLED=false", (ROOT / ".env.template").read_text())

    def test_changelog_sql_is_non_destructive(self):
        changelog_sql = (ROOT / "services" / "infdb-import" / "sql" / "changelog.sql").read_text()
        self.assertNotIn("DROP TABLE", changelog_sql.upper())
        self.assertIn("CREATE TABLE IF NOT EXISTS public.changelog", changelog_sql)


@unittest.skipUnless(DSN and CONTAINER, "Set INFDB_TEST_POSTGIS_DSN and INFDB_TEST_POSTGIS_CONTAINER")
class RolesInContainerTest(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:8]
        self.fdw = f"fdw_{suffix}"
        self.tool = f"tool_{suffix}"
        self.addCleanup(self.drop_roles)  # runs after the scratch database is gone
        database = scratch_database()
        self.dsn = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.dbname = parse_dsn(self.dsn)["dbname"]
        self.admin = connect(self.dsn)
        self.addCleanup(self.admin.close)
        execute(
            self.admin,
            """
            CREATE SCHEMA opendata;
            CREATE TABLE opendata.buildings (id INT);
            INSERT INTO opendata.buildings VALUES (1);
            CREATE SCHEMA citydb;
            CREATE TABLE citydb.feature (id INT);
            INSERT INTO citydb.feature VALUES (10);
            CREATE SCHEMA citydb_pkg;
            CREATE FUNCTION citydb_pkg.citydb_version() RETURNS TEXT LANGUAGE SQL AS 'SELECT ''5.1.4''::text';
            CREATE SCHEMA basedata;
            CREATE TABLE basedata.buildings (id INT);
            INSERT INTO basedata.buildings VALUES (7);
            CREATE SCHEMA private_data;
            CREATE TABLE private_data.secret (id INT);
            """,
        )
        self.script_dir = subprocess.run(
            ["docker", "exec", CONTAINER, "mktemp", "-d"], check=True, capture_output=True, text=True
        ).stdout.strip()
        self.addCleanup(subprocess.run, ["docker", "exec", CONTAINER, "rm", "-rf", self.script_dir], check=True)
        subprocess.run(["docker", "exec", CONTAINER, "mkdir", "-p", f"{self.script_dir}/sql"], check=True)
        for path in ("030_init-roles.sh", "sql/roles.sql"):
            subprocess.run(
                ["docker", "cp", str(DB_SERVICE / path), f"{CONTAINER}:{self.script_dir}/{path}"], check=True
            )

    def drop_roles(self):
        admin = connect(DSN)
        try:
            execute(admin, f'DROP ROLE IF EXISTS "{self.fdw}", "{self.tool}"')
        finally:
            admin.close()

    def init_roles(self, enabled="true", **env):
        env = {
            "POSTGRES_USER": parse_dsn(DSN)["user"],
            "POSTGRES_DB": self.dbname,
            "SERVICES_POSTGRES_ROLES_ENABLED": enabled,
            "SERVICES_POSTGRES_FDW_USER": self.fdw,
            "SERVICES_POSTGRES_FDW_PASSWORD": "fdw-pw",
            "SERVICES_POSTGRES_TOOL_USER": self.tool,
            "SERVICES_POSTGRES_TOOL_PASSWORD": "tool-pw",
            "SERVICES_POSTGRES_TOOL_SCHEMAS": "basedata",
            **env,
        }
        command = ["docker", "exec"]
        for name, value in env.items():
            command += ["-e", f"{name}={value}"]
        command += [CONTAINER, "bash", f"{self.script_dir}/030_init-roles.sh"]
        return subprocess.run(command, capture_output=True, text=True)

    def login(self, user, password):
        conn = connect(make_dsn(self.dsn, user=user, password=password))
        self.addCleanup(conn.close)
        return conn

    def roles(self):
        return query(self.admin, f"SELECT rolname FROM pg_roles WHERE rolname IN ('{self.fdw}', '{self.tool}')")

    def test_switch_off_creates_nothing(self):
        result = self.init_roles(enabled="false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.roles(), [])

    def test_fdw_login_only_reads_opendata_and_citydb_by_default(self):
        result = self.init_roles()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.init_roles().returncode, 0)  # rerun is repeatable

        fdw = self.login(self.fdw, "fdw-pw")
        self.assertEqual(query(fdw, "SELECT id FROM opendata.buildings"), [(1,)])
        self.assertEqual(query(fdw, "SELECT id FROM citydb.feature"), [(10,)])
        self.assertEqual(query(fdw, "SELECT citydb_pkg.citydb_version()"), [("5.1.4",)])
        # Tables the importer creates later are readable as well.
        execute(self.admin, "CREATE TABLE opendata.later (id INT); INSERT INTO opendata.later VALUES (2)")
        execute(self.admin, "CREATE TABLE citydb.later (id INT); INSERT INTO citydb.later VALUES (11)")
        self.assertEqual(query(fdw, "SELECT id FROM opendata.later"), [(2,)])
        self.assertEqual(query(fdw, "SELECT id FROM citydb.later"), [(11,)])
        for sql in (
            "INSERT INTO opendata.buildings VALUES (3)",
            "CREATE TABLE opendata.own (id INT)",
            "INSERT INTO citydb.feature VALUES (12)",
            "CREATE TABLE citydb.own (id INT)",
            "SELECT * FROM basedata.buildings",
            "SELECT * FROM private_data.secret",
            "CREATE SCHEMA own",
        ):
            with self.subTest(sql=sql), self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                execute(fdw, sql)

        # Opting into extra read-only schemas via SERVICES_POSTGRES_FDW_SCHEMAS allows SELECT only,
        # including tables subsequently created by tool_user in that shared schema.
        extra = self.init_roles(SERVICES_POSTGRES_FDW_SCHEMAS="basedata")
        self.assertEqual(extra.returncode, 0, extra.stderr)
        self.assertEqual(query(fdw, "SELECT id FROM basedata.buildings"), [(7,)])
        tool = self.login(self.tool, "tool-pw")
        execute(tool, "CREATE TABLE basedata.tool_created (id INT); INSERT INTO basedata.tool_created VALUES (42)")
        self.assertEqual(query(fdw, "SELECT id FROM basedata.tool_created"), [(42,)])
        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
            execute(fdw, "INSERT INTO basedata.buildings VALUES (8)")

    def test_untrusted_existing_protected_schema_owner_is_refused(self):
        # Tool role created earlier could have claimed the future FDW role's "$user" schema.
        first = self.init_roles(SERVICES_POSTGRES_FDW_USER="", SERVICES_POSTGRES_FDW_PASSWORD="")
        self.assertEqual(first.returncode, 0, first.stderr)
        tool = self.login(self.tool, "tool-pw")
        execute(tool, f'CREATE SCHEMA "{self.fdw}"')
        second = self.init_roles()
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("owned by untrusted role", second.stderr)

    def test_real_postgres_fdw_probe_catches_missing_remote_select_privileges(self):
        result = self.init_roles()
        self.assertEqual(result.returncode, 0, result.stderr)

        spec = importlib.util.spec_from_file_location(
            "infdb_fdw_setup_live", ROOT / "services" / "infdb-import" / "src" / "infdb_fdw_setup.py"
        )
        assert spec is not None and spec.loader is not None
        fdw_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fdw_mod)

        execute(
            self.admin,
            f"""
            CREATE EXTENSION IF NOT EXISTS postgres_fdw;
            CREATE SERVER loop_srv FOREIGN DATA WRAPPER postgres_fdw
                OPTIONS (host '127.0.0.1', port '5432', dbname '{self.dbname}');
            CREATE USER MAPPING FOR CURRENT_USER SERVER loop_srv
                OPTIONS (user '{self.fdw}', password 'fdw-pw');
            CREATE SCHEMA basedata_fdw;
            IMPORT FOREIGN SCHEMA basedata FROM SERVER loop_srv INTO basedata_fdw;
            """,
        )

        class AdminDB:
            def __init__(self, conn):
                self.conn = conn

            def execute_query(self, sql_text, params=None):
                with self.conn.cursor() as cur:
                    cur.execute(sql_text, params)
                    return [] if cur.description is None else cur.fetchall()

        admin_db = AdminDB(self.admin)
        # IMPORT FOREIGN SCHEMA succeeded via pg_catalog, but fdw_user lacks SELECT on basedata.
        with self.assertRaisesRegex(RuntimeError, "not readable from the remote server"):
            fdw_mod._validate_required_tables(admin_db, [("basedata", "basedata_fdw")])

        # Granting read-only access via SERVICES_POSTGRES_FDW_SCHEMAS makes the real LIMIT 1 probe pass.
        granted = self.init_roles(SERVICES_POSTGRES_FDW_SCHEMAS="basedata")
        self.assertEqual(granted.returncode, 0, granted.stderr)
        fdw_mod._validate_required_tables(admin_db, [("basedata", "basedata_fdw")])

    def test_tool_login_reads_inputs_writes_outputs_and_logs(self):
        result = self.init_roles()
        self.assertEqual(result.returncode, 0, result.stderr)

        tool = self.login(self.tool, "tool-pw")
        self.assertEqual(query(tool, "SELECT id FROM opendata.buildings"), [(1,)])
        self.assertEqual(query(tool, "SELECT id FROM citydb.feature"), [(10,)])
        self.assertEqual(query(tool, "SELECT citydb_pkg.citydb_version()"), [("5.1.4",)])
        execute(tool, "INSERT INTO basedata.buildings VALUES (5)")
        execute(
            tool,
            """
            CREATE SCHEMA IF NOT EXISTS basedata;
            CREATE SCHEMA IF NOT EXISTS ro_heat;
            CREATE TABLE ro_heat.result (
                id INT, changelog_id BIGINT REFERENCES public.changelog(id) ON DELETE SET NULL);
            INSERT INTO ro_heat.result SELECT 1, public.fn_begin_changelog('ro-heat');
            """,
        )
        self.assertEqual(query(self.admin, "SELECT count(*) FROM public.changelog"), [(1,)])
        # Re-running importer changelog.sql (e.g. via INFDB_IMPORT_ON_START) keeps history and grants.
        changelog_sql = (ROOT / "services" / "infdb-import" / "sql" / "changelog.sql").read_text()
        execute(self.admin, changelog_sql)
        execute(tool, "INSERT INTO ro_heat.result SELECT 2, public.fn_begin_changelog('ro-heat')")
        self.assertEqual(query(self.admin, "SELECT count(*) FROM public.changelog"), [(2,)])
        # A trigger on an administrator-owned table would run with the administrator's rights.
        execute(tool, "CREATE FUNCTION ro_heat.noop() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$")
        admin_user = parse_dsn(DSN)["user"]
        for sql in (
            "INSERT INTO opendata.buildings VALUES (3)",
            "INSERT INTO citydb.feature VALUES (13)",
            "SELECT * FROM private_data.secret",
            "DROP TABLE basedata.buildings",
            "CREATE TRIGGER t BEFORE INSERT ON basedata.buildings FOR EACH ROW EXECUTE FUNCTION ro_heat.noop()",
            f'CREATE TABLE "{admin_user}".shadow_fn (id INT)',
            f'CREATE TABLE "{self.fdw}".shadow_fn (id INT)',
        ):
            with self.subTest(sql=sql), self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                execute(tool, sql)
        for protected_schema in (admin_user, self.fdw):
            with self.subTest(schema=protected_schema), self.assertRaises(psycopg2.errors.DuplicateSchema):
                execute(tool, f'CREATE SCHEMA "{protected_schema}"')
        # public.changelog must be owned by the dedicated unprivileged NOLOGIN owner so
        # granting REFERENCES to tool_user cannot execute FK checks as a superuser.
        self.assertEqual(
            query(
                self.admin,
                "SELECT t.tableowner, r.rolsuper, r.rolcanlogin FROM pg_tables t "
                "JOIN pg_roles r ON r.rolname = t.tableowner "
                "WHERE t.schemaname = 'public' AND t.tablename = 'changelog'",
            ),
            [("infdb_changelog_owner", False, False)],
        )

    def test_administrator_and_missing_passwords_are_refused(self):
        admin_user = parse_dsn(DSN)["user"]
        self.assertNotEqual(self.init_roles(SERVICES_POSTGRES_TOOL_USER=admin_user).returncode, 0)
        self.assertNotEqual(self.init_roles(SERVICES_POSTGRES_FDW_PASSWORD="").returncode, 0)
        self.assertNotEqual(self.init_roles(SERVICES_POSTGRES_TOOL_SCHEMAS="public").returncode, 0)
        self.assertNotEqual(self.init_roles(SERVICES_POSTGRES_TOOL_SCHEMAS=admin_user).returncode, 0)
        # Each failed run rolls back completely.
        self.assertEqual(self.roles(), [])

    def test_existing_role_with_memberships_is_refused(self):
        # Membership in the administrator role would allow SET ROLE to it after the login is enabled.
        admin_user = parse_dsn(DSN)["user"]
        execute(self.admin, f'CREATE ROLE "{self.fdw}" NOLOGIN; GRANT "{admin_user}" TO "{self.fdw}"')
        result = self.init_roles()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("member of other roles", result.stderr)
        self.assertEqual(
            query(self.admin, f"SELECT rolcanlogin FROM pg_roles WHERE rolname = '{self.fdw}'"), [(False,)]
        )

    def test_restricted_roles_disable_outdb_rasters_and_gdal_drivers(self):
        result = self.init_roles()
        self.assertEqual(result.returncode, 0, result.stderr)
        for role_name in (self.fdw, self.tool):
            rows = query(self.admin, f"SELECT rolconfig FROM pg_roles WHERE rolname = '{role_name}'")
            config = rows[0][0] or []
            self.assertIn("postgis.enable_outdb_rasters=off", config)
            self.assertIn("postgis.gdal_enabled_drivers=DISABLE_ALL", config)

    def test_legacy_public_create_and_reused_fdw_writes_are_refused(self):
        # Simulate an upgraded legacy cluster where PUBLIC still holds CREATE on public.
        execute(self.admin, "GRANT CREATE ON SCHEMA public TO PUBLIC")
        legacy = self.init_roles()
        self.assertNotEqual(legacy.returncode, 0)
        self.assertIn("REVOKE CREATE ON SCHEMA", legacy.stderr)
        execute(self.admin, "REVOKE CREATE ON SCHEMA public FROM PUBLIC")

        # Simulate a reused FDW role that retained legacy write or TRIGGER privileges on opendata.buildings.
        execute(self.admin, f'CREATE ROLE "{self.fdw}" NOLOGIN')
        execute(self.admin, f'GRANT INSERT (id) ON opendata.buildings TO "{self.fdw}"')
        reused = self.init_roles()
        self.assertNotEqual(reused.returncode, 0)
        self.assertIn("retains write or trigger privileges", reused.stderr)
        execute(self.admin, f'REVOKE INSERT (id) ON opendata.buildings FROM "{self.fdw}"')

        execute(self.admin, "GRANT TRIGGER ON opendata.buildings TO PUBLIC")
        fdw_trigger = self.init_roles()
        self.assertNotEqual(fdw_trigger.returncode, 0)
        self.assertIn("retains write or trigger privileges", fdw_trigger.stderr)
        execute(self.admin, "REVOKE TRIGGER ON opendata.buildings FROM PUBLIC")

        # Simulate a reused tool role that retained write privileges on read-only opendata.buildings.
        execute(self.admin, f'CREATE ROLE "{self.tool}" NOLOGIN')
        execute(self.admin, f'GRANT UPDATE (id) ON opendata.buildings TO "{self.tool}"')
        tool_write = self.init_roles()
        self.assertNotEqual(tool_write.returncode, 0)
        self.assertIn("Tool login", tool_write.stderr)
        self.assertIn("retains write or trigger privileges", tool_write.stderr)
        execute(self.admin, f'REVOKE UPDATE (id) ON opendata.buildings FROM "{self.tool}"')

        # Simulate PUBLIC CREATE on a configured extra FDW schema (basedata).
        execute(self.admin, "GRANT CREATE ON SCHEMA basedata TO PUBLIC")
        extra_public = self.init_roles(SERVICES_POSTGRES_FDW_SCHEMAS="basedata")
        self.assertNotEqual(extra_public.returncode, 0)
        self.assertIn("configured FDW schema", extra_public.stderr)
        execute(self.admin, "REVOKE CREATE ON SCHEMA basedata FROM PUBLIC")

    def test_fdw_setup_is_atomic_enforces_read_only_and_quotes_utf8_literals(self):
        spec = importlib.util.spec_from_file_location(
            "infdb_fdw_setup_r3", ROOT / "services" / "infdb-import" / "src" / "infdb_fdw_setup.py"
        )
        assert spec is not None and spec.loader is not None
        fdw_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fdw_mod)

        # Connection-aware UTF-8 & backslash quoting and whitespace preservation.
        tricky = "  a\\b'ü€  "
        self.assertEqual(fdw_mod._quote_literal(tricky, self.admin), "'  a\\b''ü€  '")
        os.environ["INFDB_FDW_CENTRAL_PASSWORD"] = tricky
        try:
            self.assertEqual(
                fdw_mod._fdw_setting("None", "INFDB_FDW_CENTRAL_PASSWORD", strip_whitespace=False),
                tricky,
            )
        finally:
            os.environ.pop("INFDB_FDW_CENTRAL_PASSWORD", None)

        # Build a minimal InfDB-like adapter around self.admin to test real setup_fdw() end-to-end.
        admin_dsn = parse_dsn(DSN)
        admin_user = admin_dsn["user"]
        admin_pw = admin_dsn.get("password", "")

        class _Client:
            def __init__(self, conn):
                self.conn = conn

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute_query(self, sql_text, params=None, *, log_query=True):
                with self.conn.cursor() as cur:
                    cur.execute(sql_text, params)
                    return [] if cur.description is None else cur.fetchall()

        class _InfDB:
            def __init__(self, cfg, conn):
                self._cfg = cfg
                self._conn = conn

            def get_logger(self):
                import logging

                return logging.getLogger("fdw-r3-test")

            def get_toolname(self):
                return "infdb-import"

            def get_config_value(self, keys):
                return self._cfg

            def connect(self):
                return _Client(self._conn)

        good_cfg = {
            "server_name": "r3_test_srv",
            "read_only": True,
            "central_db": {
                "host": "127.0.0.1",
                "port": "5432",
                "db": self.dbname,
                "user": admin_user,
                "password": admin_pw,
            },
            "schemas": [{"foreign_schema": "basedata", "local_schema": "basedata_r3_fdw"}],
        }
        fdw_mod.setup_fdw(_InfDB(good_cfg, self.admin))

        # read_only=True must block INSERT even though the remote mapping uses the writable admin user.
        with self.assertRaises(psycopg2.Error):
            execute(self.admin, "INSERT INTO basedata_r3_fdw.buildings VALUES (999)")

        # A stale hostaddr override and a retained foreign table override in a schema removed from YAML
        # must both be cleaned up when setup_fdw() runs again with read_only=True.
        execute(
            self.admin,
            "ALTER SERVER r3_test_srv OPTIONS (ADD hostaddr '127.0.0.1');"
            "CREATE SCHEMA legacy_r3_fdw;"
            "IMPORT FOREIGN SCHEMA basedata FROM SERVER r3_test_srv INTO legacy_r3_fdw;"
            "ALTER FOREIGN TABLE legacy_r3_fdw.buildings OPTIONS (ADD updatable 'true');",
        )
        fdw_mod.setup_fdw(_InfDB(good_cfg, self.admin))
        srv_opts = query(self.admin, "SELECT srvoptions FROM pg_foreign_server WHERE srvname = 'r3_test_srv'")[0][0]
        self.assertIsNone(fdw_mod._option_value(srv_opts or [], "hostaddr"))
        with self.assertRaises(psycopg2.Error):
            execute(self.admin, "INSERT INTO legacy_r3_fdw.buildings VALUES (1000)")

        # Redirecting a foreign table's table_name within the same remote schema must be rejected.
        execute(
            self.admin,
            "CREATE TABLE basedata.other_tbl (id INT);"
            "ALTER FOREIGN TABLE basedata_r3_fdw.buildings OPTIONS (SET table_name 'other_tbl');",
        )
        with self.assertRaisesRegex(RuntimeError, "targets remote table"):
            fdw_mod.setup_fdw(_InfDB(good_cfg, self.admin))
        execute(
            self.admin,
            "ALTER FOREIGN TABLE basedata_r3_fdw.buildings OPTIONS (SET table_name 'buildings');",
        )

        # Empty unmapped schema is rejected by default.
        execute(self.admin, "CREATE SCHEMA empty_fdw_test")
        with self.assertRaisesRegex(RuntimeError, "imported zero foreign tables"):
            fdw_mod._validate_required_tables(_Client(self.admin), [("empty_remote", "empty_fdw_test")])

        # Changing foreign_schema while reusing the same local_schema must fail instead of keeping stale tables.
        mismatched_schema_cfg = {
            **good_cfg,
            "schemas": [{"foreign_schema": "opendata", "local_schema": "basedata_r3_fdw"}],
        }
        with self.assertRaisesRegex(RuntimeError, "targeting remote schema"):
            fdw_mod.setup_fdw(_InfDB(mismatched_schema_cfg, self.admin))

        # A failed retarget (e.g. pointing to a non-existent remote DB) rolls back atomically
        # so the prior working FDW server and foreign tables stay usable.
        bad_cfg = {
            **good_cfg,
            "central_db": {**good_cfg["central_db"], "db": "nonexistent_db_r3"},
        }
        with self.assertRaisesRegex(RuntimeError, "FDW setup failed"):
            fdw_mod.setup_fdw(_InfDB(bad_cfg, self.admin))
        self.assertEqual(query(self.admin, "SELECT id FROM basedata_r3_fdw.buildings"), [(7,)])


if __name__ == "__main__":
    unittest.main()
