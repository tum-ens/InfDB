import importlib.util
import sys
from pathlib import Path

MODULE_PATH = Path(__file__).parents[2] / "scripts" / "linear_heat_density_benchmark.py"
SPEC = importlib.util.spec_from_file_location("linear_heat_density_benchmark", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def test_pgpass_fields_unescape_colons_and_backslashes():
    assert MODULE._pgpass_fields(r"localhost:54329:db:user:p\:ass\\word") == [
        "localhost",
        "54329",
        "db",
        "user",
        "p:ass\\word",
    ]


def test_pgpass_password_matches_endpoint_and_wildcards(tmp_path):
    pgpass = tmp_path / "pgpass"
    pgpass.write_text("localhost:54329:infdb_dest:infdb_dest:secret\n")

    password = MODULE._pgpass_password(
        54329,
        "infdb_dest",
        "infdb_dest",
        {"PGPASSFILE": str(pgpass)},
    )
    assert password == "secret"
    assert (
        MODULE._pgpass_password(
            54328,
            "infdb",
            "infdb_user",
            {"PGPASSFILE": str(pgpass)},
        )
        is None
    )

    pgpass.write_text("*:*:*:infdb_user:wildcard-secret\n")
    assert (
        MODULE._pgpass_password(
            54328,
            "infdb",
            "infdb_user",
            {"PGPASSFILE": str(pgpass)},
        )
        == "wildcard-secret"
    )
