"""Exercise the raster registration commands without GDAL or a database."""

import __future__

import ast
import os
import shlex
import subprocess  # nosec B404 - Local shell/CLI stubs only; no database or network.
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]


def execute_nodes(nodes, source, namespace):
    tree = ast.Module(body=nodes, type_ignores=[])
    # Only fixed, checked-in repository definitions are executed, never input data.
    exec(compile(tree, str(source), "exec", flags=__future__.annotations.compiler_flag), namespace)  # nosec B102


def registration_commands(params):
    source = ROOT / "services/infdb-import/src/utils.py"
    nodes = ast.parse(source.read_text()).body
    namespace = {"quote": quote}
    execute_nodes(
        [node for node in nodes if isinstance(node, ast.FunctionDef) and node.name == "_pg_connstring_for_psql"],
        source,
        namespace,
    )
    infdb = SimpleNamespace(get_db_parameters_dict=lambda: params)
    commands = []

    def do_cmd(infdb, cmd, shell=False, check=False):
        commands.append((cmd, shell))
        return 0

    source = ROOT / "services/infdb-import/src/opendata_bavaria.py"
    loader = next(
        node
        for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "_load_dgm1"
    )
    start = next(
        i
        for i, node in enumerate(loader.body)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pgurl" for target in node.targets)
    )
    namespace.update(
        infdb=infdb,
        utils=SimpleNamespace(_pg_connstring_for_psql=namespace["_pg_connstring_for_psql"], do_cmd=do_cmd),
        shlex=shlex,
        schema="opendata",
        table_base="dgm1",
        target_table="opendata.dgm1",
        source_srid=25832,
        cog_paths=[Path("tile '$HOME'.tif")],
        _chunk_list=lambda paths, size: [paths],
        log=SimpleNamespace(info=lambda *args: None, warning=lambda *args: None),
    )
    execute_nodes(loader.body[start:], source, namespace)
    return commands


class PsqlCommandSecurityTest(unittest.TestCase):
    def test_uri_components_round_trip(self):
        params = dict(
            user="user@name",
            password="p@ss:/?#% ' \" $HOME `printf x`",
            host="localhost",  # nosec B106 - Synthetic URI test data; no DB connection.
            exposed_port=5432,
            db="db/name",
        )
        command, shell = registration_commands(params)[0]
        pipeline = command if shell else command[-1]
        uri = urlsplit(shlex.split(pipeline.split(" | ")[1])[-1])
        self.assertEqual(unquote(uri.username), params["user"])
        self.assertEqual(unquote(uri.password), params["password"])
        self.assertEqual(unquote(uri.path[1:]), params["db"])

    def test_shell_preserves_password_without_substitution(self):
        params = dict(
            user="user",
            password="$(printf REVIEW73_SUBSTITUTION >&2)",
            host="localhost",  # nosec B106 - Harmless substitution probe for local stubs.
            exposed_port=5432,
            db="infdb",
        )
        commands = registration_commands(params)
        with tempfile.TemporaryDirectory(prefix="infdb73-psql-") as tmp:
            for name, content in (
                ("psql", '#!/bin/sh\nprintf "%s\\n" "$@"\n'),
                ("raster2pgsql", "#!/bin/sh\nexit 0\n"),
            ):
                path = Path(tmp) / name
                path.write_text(content)
                path.chmod(0o700)
            command, shell = commands[0]
            argv = ["/bin/sh", "-c", command] if shell else command
            result = subprocess.run(  # nosec B603 - Repository-built commands execute only local CLI stubs.
                argv,
                env={"PATH": tmp},
                text=True,
                capture_output=True,
                check=True,
            )
        self.assertEqual(result.stderr, "")
        uri = urlsplit(result.stdout.splitlines()[-1])
        self.assertEqual(unquote(uri.password), params["password"])

    def test_raster_producer_failure_reaches_importer(self):
        source = ROOT / "services/infdb-import/src/utils.py"
        functions = [
            node
            for node in ast.parse(source.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name in ("do_cmd", "infdb_do_cmd")
        ]
        from pyinfdb.redaction import add_db_log_filter, db_command_passwords, redact_db_details, redact_db_errors

        namespace = {
            "shlex": shlex,
            "subprocess": subprocess,
            "add_db_log_filter": add_db_log_filter,
            "db_command_passwords": db_command_passwords,
            "redact_db_details": redact_db_details,
            "redact_db_errors": redact_db_errors,
        }
        execute_nodes(functions, source, namespace)
        log = SimpleNamespace(
            info=lambda *args: None,
            error=lambda *args: None,
            warning=lambda *args: None,
            addFilter=lambda *args: None,
            filters=[],
        )
        infdb = SimpleNamespace(get_worker_logger=lambda: log, get_db_parameters_dict=lambda: {})
        command, shell = registration_commands(
            dict(user="user", password="pw", host="localhost", exposed_port=5432, db="infdb")
        )[0]  # nosec B106 - Synthetic test data for local stubs.
        with tempfile.TemporaryDirectory(prefix="infdb73-pipe-") as tmp:
            for name, code in (("raster2pgsql", 7), ("psql", 0)):
                path = Path(tmp) / name
                path.write_text(f"#!/bin/sh\nexit {code}\n")
                path.chmod(0o700)
            with patch.dict(os.environ, {"PATH": tmp}):
                with self.assertRaises(subprocess.CalledProcessError) as caught:
                    namespace["do_cmd"](infdb, command, shell=shell)
                self.assertEqual(caught.exception.returncode, 7)  # nosec B604 - Checked-in commands run only local CLI stubs.

    def test_sql_commands_use_separate_arguments(self):
        commands = registration_commands(
            dict(user="user", password="pw", host="localhost", exposed_port=5432, db="infdb")
        )  # nosec B106 - Synthetic argv test data; no DB connection.
        self.assertEqual(len(commands), 5)
        for cmd, shell in commands[1:]:
            with self.subTest(command=cmd):
                self.assertFalse(shell)
                self.assertIsInstance(cmd, list)
                self.assertEqual(cmd[-2], "-c")
                self.assertIn("SELECT", cmd[-1])


if __name__ == "__main__":
    unittest.main()
