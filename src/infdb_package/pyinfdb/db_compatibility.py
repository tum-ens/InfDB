"""PostgreSQL and 3DCityDB compatibility checks for InfDB."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence, Tuple

REQUIRED_PG_MAJOR: int = 18
REQUIRED_CITYDB_VERSION: Tuple[int, int, int] = (5, 1, 4)
DEFAULT_REQUIRED_EXTENSIONS: Tuple[str, ...] = ("postgis", "timescaledb", "pgrouting")

_PG_VERSION_RE = re.compile(r"^\s*(?:(?:psql|postgres)\s*\([^)]*\)\s*)?(\d+)(?:(?:\.\d+)|(?:beta|rc|devel)|\s|$)")
_SEMVER_RE = re.compile(r"^\s*(\d+)\.(\d+)\.(\d+)(?:\b|[-+])")


class QueryExecutor(Protocol):
    """Minimal protocol satisfied by InfdbClient for read-only version checks."""

    def execute_query(self, query: str, params: Any = None) -> list[tuple[Any, ...]]: ...


@dataclass(frozen=True)
class PgDataCheckResult:
    """Result of inspecting a PostgreSQL data directory before startup."""

    compatible: bool
    expected_major: int
    found_major: int | None
    status: str
    message: str


@dataclass(frozen=True)
class StackCompatibilityReport:
    """Compatibility summary for a running InfDB PostgreSQL + 3DCityDB instance."""

    compatible: bool
    pg_major: int
    pg_version_raw: str
    citydb_version: Tuple[int, int, int] | None
    srid: int | None
    missing_extensions: Tuple[str, ...]
    issues: Tuple[str, ...]


def parse_pg_major_version(version_text: str) -> int:
    """Extract the PostgreSQL major version integer from a version string or PG_VERSION file.

    Accepts formats such as ``"18"``, ``"18.7 (Ubuntu 18.7-1.pgdg22.04+5)"``,
    ``"18beta1"``, or ``"psql (PostgreSQL) 18.7"``.

    Raises:
        ValueError: If no valid positive PostgreSQL major version can be parsed.
    """
    if not isinstance(version_text, str) or not version_text.strip():
        raise ValueError("PostgreSQL version string is empty")

    match = _PG_VERSION_RE.match(version_text)
    if not match:
        raise ValueError(f"Could not parse PostgreSQL major version from {version_text!r}")

    major = int(match.group(1))
    if major == 0:
        raise ValueError("PostgreSQL major version must be positive, got 0")
    return major


def parse_semver_tuple(version_text: str) -> Tuple[int, int, int]:
    """Parse a ``major.minor.patch`` string (e.g. ``"5.1.4"``) into a 3-int tuple.

    Raises:
        ValueError: If ``version_text`` does not start with three dot-separated integers.
    """
    if not isinstance(version_text, str) or not version_text.strip():
        raise ValueError("Version string is empty")

    match = _SEMVER_RE.match(version_text)
    if not match:
        raise ValueError(f"Could not parse semantic version from {version_text!r}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def check_pgdata_version(
    pgdata_dir: Path | str,
    expected_major: int = REQUIRED_PG_MAJOR,
) -> PgDataCheckResult:
    """Check whether a PGDATA directory is empty/uninitialized or matches ``expected_major``.

    Empty or nonexistent directories are treated as fresh volumes (compatible).
    Existing volumes with a mismatched ``PG_VERSION`` are flagged as incompatible
    so callers can halt with migration guidance before PostgreSQL fails.
    """
    if expected_major <= 0:
        raise ValueError(f"expected_major must be positive, got {expected_major}")

    pgdata = Path(pgdata_dir)
    version_file = pgdata / "PG_VERSION"

    if not version_file.exists():
        return PgDataCheckResult(
            compatible=True,
            expected_major=expected_major,
            found_major=None,
            status="fresh",
            message=f"No PG_VERSION found in {pgdata}; fresh initialization for PostgreSQL {expected_major}.",
        )

    raw = version_file.read_text(encoding="utf-8").strip()
    if not raw:
        return PgDataCheckResult(
            compatible=False,
            expected_major=expected_major,
            found_major=None,
            status="corrupt",
            message=f"PG_VERSION file in {pgdata} is empty.",
        )

    try:
        found_major = parse_pg_major_version(raw)
    except ValueError:
        return PgDataCheckResult(
            compatible=False,
            expected_major=expected_major,
            found_major=None,
            status="corrupt",
            message=f"Unrecognized PG_VERSION content in {pgdata}: {raw!r}.",
        )

    if found_major != expected_major:
        return PgDataCheckResult(
            compatible=False,
            expected_major=expected_major,
            found_major=found_major,
            status="mismatch",
            message=(
                f"PGDATA {pgdata} was initialized with PostgreSQL {found_major}, "
                f"but PostgreSQL {expected_major} is required. Back up with pg_dump/pg_dumpall "
                f"under PostgreSQL {found_major} and restore into a fresh PostgreSQL {expected_major} volume."
            ),
        )

    return PgDataCheckResult(
        compatible=True,
        expected_major=expected_major,
        found_major=found_major,
        status="ok",
        message=f"PGDATA {pgdata} matches PostgreSQL {expected_major}.",
    )


def _check_pg_version(executor: QueryExecutor, min_pg_major: int) -> Tuple[int, str, list[str]]:
    ver_rows = executor.execute_query("SHOW server_version")
    if not ver_rows or not ver_rows[0]:
        raise RuntimeError("Database did not return a server_version row")
    pg_version_raw = str(ver_rows[0][0])
    pg_major = parse_pg_major_version(pg_version_raw)
    issues = []
    if pg_major < min_pg_major:
        issues.append(f"PostgreSQL {pg_major} is older than required major version {min_pg_major}")
    return pg_major, pg_version_raw, issues


def _check_extensions(
    executor: QueryExecutor,
    required_extensions: Sequence[str],
) -> Tuple[Tuple[str, ...], list[str]]:
    ext_rows = executor.execute_query(
        "SELECT name FROM pg_available_extensions WHERE name = ANY(%s)",
        (list(required_extensions),),
    )
    available = {str(r[0]) for r in ext_rows}
    missing = tuple(ext for ext in required_extensions if ext not in available)
    issues = [f"Missing required PostgreSQL extensions: {', '.join(missing)}"] if missing else []
    return missing, issues


def _check_citydb_version(
    executor: QueryExecutor,
    min_citydb: Tuple[int, int, int],
) -> Tuple[Tuple[int, int, int] | None, list[str]]:
    try:
        cdb_rows = executor.execute_query("SELECT version FROM citydb_pkg.citydb_version()")
    except Exception as exc:
        return None, [f"3DCityDB version check failed: {exc}"]

    if not cdb_rows or not cdb_rows[0]:
        return None, ["citydb_pkg.citydb_version() returned no rows"]

    try:
        citydb_version = parse_semver_tuple(str(cdb_rows[0][0]))
    except ValueError as exc:
        return None, [f"3DCityDB version check failed: {exc}"]
    if citydb_version < min_citydb:
        got = ".".join(map(str, citydb_version))
        want = ".".join(map(str, min_citydb))
        return citydb_version, [f"3DCityDB {got} is older than required version {want}"]
    return citydb_version, []


def _check_srid(
    executor: QueryExecutor,
    expected_srid: int | None,
) -> Tuple[int | None, list[str]]:
    try:
        srs_rows = executor.execute_query("SELECT srid FROM citydb.database_srs LIMIT 1")
    except Exception as exc:
        return None, [f"3DCityDB SRID check failed: {exc}"]

    if not srs_rows or not srs_rows[0] or srs_rows[0][0] is None:
        return None, ["citydb.database_srs has no SRID entry"]

    srid = int(srs_rows[0][0])
    if expected_srid is not None and srid != expected_srid:
        return srid, [f"3DCityDB SRID is {srid}, expected {expected_srid}"]
    return srid, []


def verify_server_stack(
    executor: QueryExecutor,
    *,
    min_pg_major: int = REQUIRED_PG_MAJOR,
    min_citydb: Tuple[int, int, int] = REQUIRED_CITYDB_VERSION,
    required_extensions: Sequence[str] = DEFAULT_REQUIRED_EXTENSIONS,
    expected_srid: int | None = None,
) -> StackCompatibilityReport:
    """Inspect a live database connection for PostgreSQL, extensions, and 3DCityDB readiness.

    Checks ``pg_available_extensions`` so extensions installed in the server image
    (and ready for ``CREATE EXTENSION`` on demand, such as ``pgrouting``) count as present.
    """
    if min_pg_major <= 0:
        raise ValueError(f"min_pg_major must be positive, got {min_pg_major}")

    pg_major, pg_version_raw, pg_issues = _check_pg_version(executor, min_pg_major)
    missing, ext_issues = _check_extensions(executor, required_extensions)
    citydb_version, cdb_issues = _check_citydb_version(executor, min_citydb)
    srid, srid_issues = _check_srid(executor, expected_srid)
    issues = tuple(pg_issues + ext_issues + cdb_issues + srid_issues)

    return StackCompatibilityReport(
        compatible=not issues,
        pg_major=pg_major,
        pg_version_raw=pg_version_raw,
        citydb_version=citydb_version,
        srid=srid,
        missing_extensions=missing,
        issues=issues,
    )
