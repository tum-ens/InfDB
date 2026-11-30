"""Unit tests for PostgreSQL 18 / 3DCityDB 5.1.4 compatibility checks and Docker config."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pyinfdb.db_compatibility import (
    REQUIRED_CITYDB_VERSION,
    REQUIRED_PG_MAJOR,
    check_pgdata_version,
    parse_pg_major_version,
    parse_semver_tuple,
    verify_server_stack,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO_ROOT / "services" / "infdb-db" / "infdb-entrypoint.sh"


class FakeExecutor:
    """In-memory query responder for testing verify_server_stack without a DB."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, Any]] = []

    def execute_query(self, query: str, params: Any = None) -> list[tuple[Any, ...]]:
        self.calls.append((query, params))
        for key, value in self.responses.items():
            if key in query:
                if isinstance(value, Exception):
                    raise value
                return value
        return []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", 1),
        ("18", 18),
        ("18\n", 18),
        ("  17  ", 17),
        ("18.7 (Ubuntu 18.7-1.pgdg22.04+5)", 18),
        ("18beta1", 18),
        ("18rc1", 18),
        ("18devel", 18),
        ("psql (PostgreSQL) 18.7", 18),
        ("postgres (PostgreSQL) 17.4", 17),
    ],
)
def test_parse_pg_major_version_valid(raw: str, expected: int) -> None:
    assert parse_pg_major_version(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "abc", "0", "-1", "PostgreSQL 18", "18x"])
def test_parse_pg_major_version_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_pg_major_version(raw)


def test_parse_pg_major_version_rejects_non_string() -> None:
    with pytest.raises(ValueError):
        parse_pg_major_version(18)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5.1.4", (5, 1, 4)),
        (" 5.1.4-rc1 ", (5, 1, 4)),
        ("5.1.0+build1", (5, 1, 0)),
    ],
)
def test_parse_semver_tuple_valid(raw: str, expected: tuple[int, int, int]) -> None:
    assert parse_semver_tuple(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "5.1", "v5.1.4", "a.b.c"])
def test_parse_semver_tuple_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_semver_tuple(raw)


def test_parse_semver_tuple_rejects_non_string() -> None:
    with pytest.raises(ValueError):
        parse_semver_tuple(None)  # type: ignore[arg-type]


def test_check_pgdata_version_fresh_directory(tmp_path: Path) -> None:
    result = check_pgdata_version(tmp_path)
    assert result.compatible is True
    assert result.status == "fresh"
    assert result.expected_major == REQUIRED_PG_MAJOR
    assert result.found_major is None
    assert str(tmp_path) in result.message
    assert str(REQUIRED_PG_MAJOR) in result.message


@pytest.mark.parametrize("major", [1, 18, 300])
def test_check_pgdata_version_matching_major(tmp_path: Path, major: int) -> None:
    (tmp_path / "PG_VERSION").write_text(f"{major}\n", encoding="utf-8")
    result = check_pgdata_version(tmp_path, expected_major=major)
    assert result.compatible is True
    assert result.status == "ok"
    assert result.found_major == major
    assert result.expected_major == major
    assert str(major) in result.message


@pytest.mark.parametrize(("found", "expected"), [(17, 18), (19, 18)])
def test_check_pgdata_version_mismatch_older_and_newer(tmp_path: Path, found: int, expected: int) -> None:
    (tmp_path / "PG_VERSION").write_text(f"{found}\n", encoding="utf-8")
    result = check_pgdata_version(tmp_path, expected_major=expected)
    assert result.compatible is False
    assert result.status == "mismatch"
    assert result.found_major == found
    assert result.expected_major == expected
    assert str(found) in result.message
    assert str(expected) in result.message
    assert "pg_dump" in result.message


def test_check_pgdata_version_empty_and_corrupt(tmp_path: Path) -> None:
    (tmp_path / "PG_VERSION").write_text("   \n", encoding="utf-8")
    empty_res = check_pgdata_version(tmp_path)
    assert empty_res.compatible is False
    assert empty_res.status == "corrupt"
    assert empty_res.found_major is None
    assert "empty" in empty_res.message

    (tmp_path / "PG_VERSION").write_text("not-a-version\n", encoding="utf-8")
    corrupt_res = check_pgdata_version(tmp_path)
    assert corrupt_res.compatible is False
    assert corrupt_res.status == "corrupt"
    assert corrupt_res.found_major is None
    assert "not-a-version" in corrupt_res.message


@pytest.mark.parametrize("bad_major", [0, -1])
def test_check_pgdata_version_invalid_expected_major(tmp_path: Path, bad_major: int) -> None:
    with pytest.raises(ValueError):
        check_pgdata_version(tmp_path, expected_major=bad_major)


def test_verify_server_stack_all_green_exact_and_newer() -> None:
    executor_exact = FakeExecutor(
        {
            "SHOW server_version": [("18.7 (Ubuntu 18.7-1.pgdg22.04+5)",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": [("5.1.4",)],
            "database_srs": [(int("25832"),)],
        }
    )
    report = verify_server_stack(executor_exact, expected_srid=25832)
    assert report.compatible is True
    assert report.pg_major == 18
    assert report.pg_version_raw == "18.7 (Ubuntu 18.7-1.pgdg22.04+5)"
    assert report.citydb_version == REQUIRED_CITYDB_VERSION
    assert report.srid == 25832
    assert report.missing_extensions == ()
    assert report.issues == ()

    # Newer major PG (19 > 18) and newer 3DCityDB (5.2.0 > 5.1.4) must also pass; min_pg_major=1 allowed
    executor_newer = FakeExecutor(
        {
            "SHOW server_version": [("19.0",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": [("5.2.0",)],
            "database_srs": [(25832,)],
        }
    )
    report_newer = verify_server_stack(executor_newer, min_pg_major=1, expected_srid=None)
    assert report_newer.compatible is True
    assert report_newer.pg_major == 19
    assert report_newer.citydb_version == (5, 2, 0)
    assert report_newer.srid == 25832


@pytest.mark.parametrize("wrong_srid", [4326, 30350])
def test_verify_server_stack_detects_pg17_old_citydb_missing_ext_and_srid(wrong_srid: int) -> None:
    executor = FakeExecutor(
        {
            "SHOW server_version": [("17.5",)],
            "pg_available_extensions": [("postgis",)],
            "citydb_version": [("5.1.0",)],
            "database_srs": [(wrong_srid,)],
        }
    )
    report = verify_server_stack(executor, expected_srid=25832)
    assert report.compatible is False
    assert report.pg_major == 17
    assert report.citydb_version == (5, 1, 0)
    assert report.srid == wrong_srid
    assert report.missing_extensions == ("timescaledb", "pgrouting")
    assert any("PostgreSQL 17" in i and "18" in i for i in report.issues)
    assert any("timescaledb" in i and "pgrouting" in i for i in report.issues)
    assert any("5.1.0" in i and "5.1.4" in i for i in report.issues)
    assert any(str(wrong_srid) in i and "25832" in i for i in report.issues)


def test_verify_server_stack_handles_empty_and_errors() -> None:
    for bad in (0, -1):
        with pytest.raises(ValueError):
            verify_server_stack(FakeExecutor({}), min_pg_major=bad)

    with pytest.raises(RuntimeError, match="server_version"):
        verify_server_stack(FakeExecutor({"SHOW server_version": []}))

    executor_empty = FakeExecutor(
        {
            "SHOW server_version": [("18.7",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": [],
            "database_srs": [],
        }
    )
    report_empty = verify_server_stack(executor_empty)
    assert report_empty.compatible is False
    assert report_empty.citydb_version is None
    assert report_empty.srid is None
    assert any("no rows" in i for i in report_empty.issues)
    assert any("no SRID" in i for i in report_empty.issues)

    executor_null_srid = FakeExecutor(
        {
            "SHOW server_version": [("18.7",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": [("5.1.4",)],
            "database_srs": [(None,)],
        }
    )
    report_null_srid = verify_server_stack(executor_null_srid, expected_srid=25832)
    assert report_null_srid.compatible is False
    assert report_null_srid.srid is None
    assert any("no SRID" in i for i in report_null_srid.issues)

    executor_err = FakeExecutor(
        {
            "SHOW server_version": [("18.7",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": RuntimeError("schema citydb_pkg missing"),
            "database_srs": RuntimeError("relation database_srs missing"),
        }
    )
    report_err = verify_server_stack(executor_err)
    assert report_err.compatible is False
    assert any("schema citydb_pkg missing" in i for i in report_err.issues)
    assert any("relation database_srs missing" in i for i in report_err.issues)

    executor_bad_ver = FakeExecutor(
        {
            "SHOW server_version": [("18.7",)],
            "pg_available_extensions": [("postgis",), ("timescaledb",), ("pgrouting",)],
            "citydb_version": [("not-a-semver",)],
            "database_srs": [(25832,)],
        }
    )
    report_bad_ver = verify_server_stack(executor_bad_ver)
    assert report_bad_ver.compatible is False
    assert report_bad_ver.citydb_version is None
    assert any("not-a-semver" in i for i in report_bad_ver.issues)


def test_dockerfiles_and_docs_aligned_to_pg18_and_citydb_5_1_4() -> None:
    db_df = (REPO_ROOT / "services" / "infdb-db" / "Dockerfile").read_text(encoding="utf-8")
    imp_df = (REPO_ROOT / "services" / "infdb-import" / "Dockerfile").read_text(encoding="utf-8")
    bld_df = (REPO_ROOT / "tools" / "infdb-basedata-buildings" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM timescale/timescaledb-ha:pg18@sha256:" in db_df
    assert "postgresql-18-pgrouting" in db_df
    assert "COPY 3dcitydb-5.1.4 /tmp/3dcitydb" in db_df
    assert "infdb-entrypoint.sh" in db_df
    assert "postgresql-client-18" in imp_df
    assert "postgresql-client-17" not in imp_df
    assert "postgresql-client-18" in bld_df
    assert "postgresql-client-17" not in bld_df
    citydb_dir = REPO_ROOT / "services" / "infdb-db" / "3dcitydb-5.1.4"
    assert (citydb_dir / "version.txt").read_text(encoding="utf-8").strip() == "5.1.4"
    assert not list(citydb_dir.rglob("*Zone.Identifier*"))
    assert not (REPO_ROOT / "services" / "infdb-db" / "3dcitydb-5.1.0").exists()


def _setup_fake_entrypoint_env(tmp_path: Path, pg_version_content: str | None) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_pg = fake_bin / "postgres"
    fake_pg.write_text("#!/usr/bin/env bash\necho 'postgres (PostgreSQL) 18.7'\n", encoding="utf-8")
    fake_pg.chmod(fake_pg.stat().st_mode | stat.S_IXUSR)

    fake_upstream = tmp_path / "fake-upstream.sh"
    fake_upstream.write_text('#!/usr/bin/env bash\necho "DELEGATED:$*"\n', encoding="utf-8")
    fake_upstream.chmod(fake_upstream.stat().st_mode | stat.S_IXUSR)

    pgdata = tmp_path / "pgdata"
    pgdata.mkdir()
    if pg_version_content is not None:
        (pgdata / "PG_VERSION").write_text(pg_version_content, encoding="utf-8")

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["PGDATA"] = str(pgdata)
    env["INFDB_UPSTREAM_ENTRYPOINT"] = str(fake_upstream)
    return env, pgdata


@pytest.mark.parametrize("vol_major", ["17", "19"])
def test_entrypoint_guard_rejects_mismatched_volume_without_touching_files(tmp_path: Path, vol_major: str) -> None:
    env, pgdata = _setup_fake_entrypoint_env(tmp_path, f"{vol_major}\n")
    proc = subprocess.run(["bash", str(ENTRYPOINT), "postgres"], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 64
    assert f"PostgreSQL {vol_major}" in proc.stderr
    assert "PostgreSQL 18" in proc.stderr
    assert "pg_dump" in proc.stderr
    assert (pgdata / "PG_VERSION").read_text(encoding="utf-8") == f"{vol_major}\n"


def test_entrypoint_guard_respects_dash_d_override(tmp_path: Path) -> None:
    env, _ = _setup_fake_entrypoint_env(tmp_path, "18\n")
    alt_pgdata = tmp_path / "alt-pg17"
    alt_pgdata.mkdir()
    (alt_pgdata / "PG_VERSION").write_text("17\n", encoding="utf-8")
    proc = subprocess.run(
        ["bash", str(ENTRYPOINT), "postgres", "-D", str(alt_pgdata)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 64
    assert str(alt_pgdata) in proc.stderr


@pytest.mark.parametrize("bad_pg_ver", ["", "   \n", "corrupt\n"])
def test_entrypoint_guard_rejects_empty_or_corrupt_pg_version(tmp_path: Path, bad_pg_ver: str) -> None:
    env, _ = _setup_fake_entrypoint_env(tmp_path, bad_pg_ver)
    proc = subprocess.run(["bash", str(ENTRYPOINT), "postgres"], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 64
    assert "Corrupt or empty PG_VERSION" in proc.stderr


@pytest.mark.parametrize(
    ("pg_ver", "args"),
    [
        (None, ["postgres"]),
        ("18\n", ["postgres", "-c", "max_connections=200"]),
        ("17\n", ["postgres", "--version"]),
        ("17\n", ["bash", "-lc", "echo ok"]),
    ],
)
def test_entrypoint_guard_delegates_valid_or_non_server_invocations(
    tmp_path: Path, pg_ver: str | None, args: list[str]
) -> None:
    env, _ = _setup_fake_entrypoint_env(tmp_path, pg_ver)
    proc = subprocess.run(["bash", str(ENTRYPOINT), *args], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0
    assert proc.stdout.strip() == f"DELEGATED:{' '.join(args)}"
