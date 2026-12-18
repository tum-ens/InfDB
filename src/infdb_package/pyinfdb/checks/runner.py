"""Run the data-quality checks of a tool and log the outcome.

The checks are read-only, AGS-scoped SELECT statements (a tool's ``checks/sql``).
They run after the tool's SQL pipeline has finished for an AGS. Each check
returns the rows that violate an expectation. ``threshold`` is the share of
violations still accepted, in percent. With ``0`` (default) any returned row
fails the check. Above ``0`` the query must have a column ``total``, the number
of checked items (also when it returns no row), and the check fails when the
returned rows are more than ``threshold`` percent of it.

Nothing is written to the database: results go to the log. In a CI job
(``CI=true``, set by GitLab) they are also written to a JUnit XML report
``reports/<tool>_<ags>.xml`` next to the check SQL directory.
This keeps the checks safe to run while several AGS are processed in parallel
against the shared database.

The checks only run when the environment variable ``SILENT_CHECKS`` is ``on``
(default ``off``, so normal and daily runs are unaffected). In that mode a check
with severity ``error`` that is not passed, or a check whose SQL fails, makes
the tool exit with an error. Checks with severity ``warn`` are only logged.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .junit import write_report
from .metadata import Check, load_checks

_LOG_PREFIX = "[data-quality]"
_ENV_VAR = "SILENT_CHECKS"
_SAMPLE_ROWS = 5  # violating rows shown in the log and the report
_SAMPLE_VALUE_LENGTH = 60

# Relative to the tool directory, which is the working directory of a tool run.
DEFAULT_SQL_DIR = os.path.join("checks", "sql")


class SilentCheckError(RuntimeError):
    """Raised when checks are enabled and an ``error`` check fails or a check cannot run."""


def checks_enabled() -> bool:
    """Reads ``SILENT_CHECKS``: ``on`` enables the checks, ``off`` or unset disables them.

    Any other value raises, so a typo cannot silently disable the checks.
    """
    raw = os.environ.get(_ENV_VAR, "off").strip().lower()
    if raw in ("", "off"):
        return False
    if raw == "on":
        return True
    raise ValueError(f"{_ENV_VAR} must be 'on' or 'off', got {raw!r}")


@dataclass
class CheckResult:
    """Outcome of running a single check."""

    check: Check
    violations: int
    passed: bool
    total: Optional[int] = None  # checked items; only known for a threshold above 0 with violations
    sample: List[str] = field(default_factory=list)  # the first violating rows, as ``column=value`` text

    @property
    def summary(self) -> str:
        """Measured violations and the allowed share, for the log and the report."""
        measured = f"violations={self.violations}"
        if self.total:
            measured += f" total={self.total} share={100 * self.violations / self.total:.2f}%"
        return f"{measured} threshold={self.check.threshold}%"


def _columns(db: Any) -> List[str]:
    """Column names of the last query, empty when the client does not expose them."""
    description = getattr(getattr(db, "cur", None), "description", None)
    return [column[0] for column in description] if description else []


def _describe(columns: List[str], row: Tuple[Any, ...]) -> str:
    """One violating row as ``column=value`` text; long values (geometries) are cut."""
    names = columns if len(columns) == len(row) else [str(i) for i in range(len(row))]
    values = [str(value) for value in row]
    return ", ".join(
        f"{name}={value if len(value) <= _SAMPLE_VALUE_LENGTH else value[:_SAMPLE_VALUE_LENGTH] + '...'}"
        for name, value in zip(names, values, strict=True)
    )


def _run_one(db: Any, check: Check, format_params: Dict[str, Any], log: logging.Logger) -> CheckResult:
    """Executes one check and returns how many rows violated it."""
    sql = db.format_sql(check.sql, format_params)
    rows = db.execute_query(sql)
    violations = len(rows)
    columns = _columns(db)
    sample = [_describe(columns, row) for row in rows[:_SAMPLE_ROWS]]
    if check.threshold == 0:
        return CheckResult(check=check, violations=violations, passed=not violations, sample=sample)

    # also without a violation, so a missing column does not show up only on the day the first row appears
    if "total" not in columns:
        raise ValueError(f"threshold {check.threshold} needs a column 'total' with the number of checked items")
    if not violations:
        return CheckResult(check=check, violations=0, passed=True)
    total = int(rows[0][columns.index("total")])
    if total < violations:
        raise ValueError(f"total={total} is smaller than the {violations} returned rows")
    passed = violations * 100 <= check.threshold * total  # exact: threshold is a Decimal
    return CheckResult(check=check, violations=violations, passed=passed, total=total, sample=sample)


def _run_and_log(
    db: Any,
    check: Check,
    format_params: Dict[str, Any],
    log: logging.Logger,
    results: List[CheckResult],
    broken: List[Tuple[Check, str]],
) -> None:
    """Runs one check, logs its outcome and appends it to ``results``.

    A check that cannot run is logged and appended to ``broken`` instead, so the remaining checks still run.
    """
    ags = format_params.get("ags")
    try:
        result = _run_one(db, check, format_params, log)
    except Exception as exc:  # a check that cannot run is a failure, never a pass
        log.error("%s ERROR name=%s ags=%s (%s)", _LOG_PREFIX, check.name, ags, exc)
        broken.append((check, str(exc)))
        return

    results.append(result)

    if result.passed:
        log.info("%s PASS name=%s ags=%s %s", _LOG_PREFIX, check.name, ags, result.summary)
    else:
        level = logging.ERROR if check.is_error else logging.WARNING
        status = "FAIL" if check.is_error else "WARN"
        log.log(
            level,
            "%s %s name=%s ags=%s %s severity=%s -- %s",
            _LOG_PREFIX,
            status,
            check.name,
            ags,
            result.summary,
            check.severity,
            check.description,
        )
        for line in result.sample:
            log.log(level, "%s   violating row: %s", _LOG_PREFIX, line)


def run_checks(
    db: Any, format_params: Dict[str, Any], log: logging.Logger, sql_dir: str = DEFAULT_SQL_DIR
) -> List[CheckResult]:
    """Runs all checks for the given AGS and logs the outcome of each.

    Does nothing unless ``SILENT_CHECKS=on``. Runs every check, also after one that cannot run, and
    raises ``SilentCheckError`` at the end when a check could not run or an ``error`` check is not
    passed. Also raises when ``sql_dir`` is missing.

    Args:
        db: Connected InfDB client exposing ``execute_query``.
        format_params: Substitution values for the check SQL (needs at least
            ``output_schema`` and ``ags``).
        log: Logger to report the outcome to.
        sql_dir: Directory holding the check SQL files of the calling tool.

    Returns:
        One CheckResult per check, in execution order.
    """
    ags = format_params.get("ags")
    if not checks_enabled():
        log.info("%s Skipped for AGS %s (%s is not 'on')", _LOG_PREFIX, ags, _ENV_VAR)
        return []

    try:
        checks = load_checks(sql_dir)
    except FileNotFoundError as exc:
        raise SilentCheckError(f"check directory not found: {os.path.abspath(sql_dir)}") from exc
    except ValueError as exc:
        raise SilentCheckError(f"invalid check header: {exc}") from exc

    if not checks:
        log.info("%s No checks found; skipping.", _LOG_PREFIX)
        return []

    log.info("%s Running %d check(s) for AGS %s", _LOG_PREFIX, len(checks), ags)

    tool = checks[0].tool or "unknown-tool"
    report_path = os.path.join(os.path.dirname(os.path.normpath(sql_dir)), "reports", f"{tool}_{ags}.xml")

    results: List[CheckResult] = []
    broken: List[Tuple[Check, str]] = []
    try:
        for check in checks:
            _run_and_log(db, check, format_params, log, results, broken)
    finally:
        # Only GitLab reads the report; a local run has the log.
        if os.environ.get("CI") == "true":
            write_report(
                report_path, f"{tool}.{ags}", [(r.check, r.summary, r.passed, r.sample) for r in results], broken
            )
            log.info("%s Report written to %s", _LOG_PREFIX, report_path)

    failed = [r for r in results if not r.passed]
    log.info(
        "%s Finished for AGS %s: %d passed, %d flagged, %d could not run",
        _LOG_PREFIX,
        ags,
        len(results) - len(failed),
        len(failed),
        len(broken),
    )

    # All checks have run and are reported by now; only here does the tool fail.
    problems = [f"check {check.name} could not run for AGS {ags}: {message}" for check, message in broken]
    failed_errors = [r.check.name for r in failed if r.check.is_error]
    if failed_errors:
        problems.append(f"error check(s) failed for AGS {ags}: {', '.join(failed_errors)}")
    if problems:
        raise SilentCheckError("; ".join(problems))
    return results
