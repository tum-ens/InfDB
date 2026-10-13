"""Offline SQL contract and init wiring checks; no PostgreSQL server required."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1]
ROOT = SERVICE.parents[1]
VARIABLES = [
    "SERVICES_POSTGRES_FDW_USER",
    "SERVICES_POSTGRES_FDW_PASSWORD",
    "SERVICES_POSTGRES_TOOL_USER",
    "SERVICES_POSTGRES_TOOL_PASSWORD",
    "SERVICES_POSTGRES_TOOL_SCHEMAS",
]


class RoleSetupTest(unittest.TestCase):
    def setUp(self):
        self.sql = (SERVICE / "sql/roles.sql").read_text()

    def test_init_order_and_sql_is_not_run_twice_by_entrypoint(self):
        dockerfile = (SERVICE / "Dockerfile").read_text()
        self.assertLess(dockerfile.index("COPY 020_"), dockerfile.index("COPY 030_"))
        self.assertIn("COPY sql/roles.sql /docker-entrypoint-initdb.d/sql/roles.sql", dockerfile)
        self.assertIn("chmod +x /docker-entrypoint-initdb.d/030_init-roles.sh", dockerfile)

    def test_env_wiring_and_empty_defaults(self):
        compose = (SERVICE / "compose.yml").read_text()
        template = (ROOT / ".env.template").read_text()
        for variable in VARIABLES:
            self.assertIn(f"{variable}: ${{{variable}:-}}", compose)
            self.assertRegex(template, rf"(?m)^{variable}=$")
            self.assertIn(variable, self.sql)

    def test_wrapper_is_repeatable_and_keeps_secrets_out_of_arguments(self):
        # A fake psql captures actual arguments/environment, without executing SQL.
        with tempfile.TemporaryDirectory(prefix="infdb-166-") as directory:
            fake = Path(directory) / "psql"
            fake.write_text(
                "#!/usr/bin/env python3\nimport json, os, sys\n"
                "print(json.dumps({'args': sys.argv[1:], 'env': "
                "{k: v for k, v in os.environ.items() if k.startswith('SERVICES_POSTGRES_')}}))\n"
            )
            fake.chmod(0o755)
            env = {key: value for key, value in os.environ.items() if key not in VARIABLES}
            env.update(PATH=directory + os.pathsep + env["PATH"], POSTGRES_USER="admin", POSTGRES_DB="infdb")
            command = ["bash", str(SERVICE / "030_init-roles.sh")]
            first = json.loads(subprocess.check_output(command, env=env, text=True))
            second = json.loads(subprocess.check_output(command, env=env, text=True))
            self.assertEqual(first, second)
            self.assertEqual({key: first["env"][key] for key in VARIABLES}, dict.fromkeys(VARIABLES, ""))
            self.assertEqual(
                first["args"],
                [
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "--username",
                    "admin",
                    "--dbname",
                    "infdb",
                    "-f",
                    str(SERVICE / "sql/roles.sql"),
                ],
            )
            secret = "quotes'\\\"$; do not interpolate"
            env.update(SERVICES_POSTGRES_TOOL_USER="tool runner", SERVICES_POSTGRES_TOOL_PASSWORD=secret)
            configured = json.loads(subprocess.check_output(command, env=env, text=True))
            self.assertEqual(configured["env"]["SERVICES_POSTGRES_TOOL_PASSWORD"], secret)
            self.assertNotIn(secret, " ".join(configured["args"]))

    def test_transactional_guarded_role_and_schema_creation(self):
        self.assertRegex(self.sql, r"(?s)BEGIN;.*DO \$\$.*COMMIT;")
        self.assertIn("pg_advisory_xact_lock(166030)", self.sql)
        for name in ("group_name", "login_name"):
            self.assertRegex(
                self.sql,
                rf"(?s)IF NOT EXISTS \(SELECT 1 FROM pg_roles WHERE rolname = {name}\) THEN\s+"
                rf"EXECUTE format\('CREATE ROLE %I",
            )
        self.assertIn("CREATE SCHEMA IF NOT EXISTS %I", self.sql)
        self.assertNotRegex(self.sql, r"\bDROP\s+(ROLE|SCHEMA|TABLE)\b")

    def test_login_opt_in_and_collisions_are_checked(self):
        self.assertRegex(self.sql, r"(?s)IF login_name = '' THEN.*CONTINUE;.*IF login_password = '' THEN")
        self.assertIn("fdw_user = tool_user", self.sql)
        self.assertIn("login_name = current_user", self.sql)
        self.assertIn("octet_length(login_name) > 63", self.sql)
        self.assertIn("NOT m.admin_option", self.sql)
        self.assertIn("r.rolname <> group_name", self.sql)
        for attribute in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls"):
            self.assertIn(f"role_info.{attribute}", self.sql)
        self.assertIn("NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS", self.sql)
        self.assertIn("LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS", self.sql)

    def test_fdw_gets_only_opendata_select(self):
        grants = re.findall(r"GRANT\s+[^;']+TO infdb_fdw", self.sql)
        self.assertEqual(len(grants), 4)
        for grant in grants:
            if grant.startswith("GRANT CONNECT ON DATABASE"):
                continue
            if grant == "GRANT SELECT ON TABLES TO infdb_fdw":
                self.assertRegex(self.sql, r"IN SCHEMA opendata\s+GRANT SELECT ON TABLES TO infdb_fdw")
            else:
                self.assertIn("opendata", grant)
            self.assertNotRegex(grant, r"INSERT|UPDATE|DELETE|CREATE|ALL PRIVILEGES|SEQUENCES")
        self.assertNotRegex(self.sql, r"TO PUBLIC|WITH GRANT OPTION|GRANT .*current_user")

    def test_tool_schema_allowlist_and_existing_objects(self):
        self.assertIn("tool_schemas text[] := ARRAY['opendata']", self.sql)
        self.assertIn("string_to_array(current_setting('infdb.tool_schemas'), ',')", self.sql)
        self.assertIn("('public', 'information_schema', 'citydb', 'citydb_pkg')", self.sql)
        self.assertIn("GRANT USAGE, CREATE ON SCHEMA %I TO infdb_tool", self.sql)
        self.assertIn("ON ALL TABLES IN SCHEMA %I TO infdb_tool", self.sql)
        self.assertIn("ON ALL SEQUENCES IN SCHEMA %I TO infdb_tool", self.sql)
        self.assertIn("IF to_regclass('public.changelog') IS NOT NULL THEN", self.sql)
        self.assertNotIn("ON ALL TABLES IN SCHEMA public", self.sql)

    def test_defaults_cover_admin_group_and_actual_tool_login(self):
        self.assertIn("ARRAY[current_user::text, 'infdb_tool']", self.sql)
        self.assertIn("creators := array_append(creators, tool_user)", self.sql)
        self.assertIn("FOREACH creator_name IN ARRAY creators LOOP", self.sql)
        self.assertEqual(self.sql.count("ALTER DEFAULT PRIVILEGES FOR ROLE %I"), 3)
        self.assertIn("ON TABLES TO infdb_tool", self.sql)
        self.assertIn("ON SEQUENCES TO infdb_tool", self.sql)
        self.assertIn("IN SCHEMA opendata", self.sql)

    def test_passwords_are_quoted_and_settings_do_not_print_them(self):
        self.assertIn("ALTER ROLE %I PASSWORD %L", self.sql)
        for variable in ("fdw_password", "tool_password"):
            self.assertIn(
                f"set_config('infdb.{variable}', :'{variable}', true) IS NOT NULL AS {variable}_set", self.sql
            )
        self.assertIn("\\gset", self.sql)


if __name__ == "__main__":
    unittest.main()
