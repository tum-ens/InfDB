"""Run the data-quality checks of a tool and log the outcome.

The checks are read-only, AGS-scoped SELECT statements (a tool's ``checks/sql``).
They run after the tool's SQL pipeline has finished for an AGS. Each check
returns the rows that violate an expectation; a check passes when the number
of returned rows is at most its declared ``threshold``.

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
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .junit import write_report
from .metadata import Check, load_checks

_LOG_PREFIX = "[data-quality]"
_ENV_VAR = "SILENT_CHECKS"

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


def _run_one(db: Any, check: Check, format_params: Dict[str, Any], log: logging.Logger) -> CheckResult:
    """Executes one check and returns how many rows violated it."""
    sql = check.sql.format(**format_params)
    rows = db.execute_query(sql)
    violations = len(rows)
    passed = violations <= check.threshold
    return CheckResult(check=check, violations=violations, passed=passed)


def _run_and_log(
    db: Any, check: Check, format_params: Dict[str, Any], log: logging.Logger, results: List[CheckResult]
) -> None:
    """Runs one check, logs its outcome and appends it to ``results``."""
    ags = format_params.get("ags")
    try:
        result = _run_one(db, check, format_params, log)
    except Exception as exc:  # a check that cannot run is a failure, never a pass
        log.error("%s ERROR name=%s ags=%s (%s)", _LOG_PREFIX, check.name, ags, exc)
        raise SilentCheckError(f"check {check.name} could not run for AGS {ags}: {exc}") from exc

    results.append(result)

    if result.passed:
        log.info(
            "%s PASS name=%s ags=%s violations=%d threshold=%d",
            _LOG_PREFIX,
            check.name,
            ags,
            result.violations,
            check.threshold,
        )
    else:
        level = logging.ERROR if check.is_error else logging.WARNING
        status = "FAIL" if check.is_error else "WARN"
        log.log(
            level,
            "%s %s name=%s ags=%s violations=%d threshold=%d severity=%s -- %s",
            _LOG_PREFIX,
            status,
            check.name,
            ags,
            result.violations,
            check.threshold,
            check.severity,
            check.description,
        )


def run_checks(
    db: Any, format_params: Dict[str, Any], log: logging.Logger, sql_dir: str = DEFAULT_SQL_DIR
) -> List[CheckResult]:
    """Runs all checks for the given AGS and logs the outcome of each.

    Does nothing unless ``SILENT_CHECKS=on``. Raises ``SilentCheckError`` when a
    check cannot run, ``sql_dir`` is missing or an ``error`` check is not passed.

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

    if not checks:
        log.info("%s No checks found; skipping.", _LOG_PREFIX)
        return []

    log.info("%s Running %d check(s) for AGS %s", _LOG_PREFIX, len(checks), ags)

    tool = checks[0].tool or "unknown-tool"
    report_path = os.path.join(os.path.dirname(os.path.normpath(sql_dir)), "reports", f"{tool}_{ags}.xml")

    results: List[CheckResult] = []
    broken: Optional[Tuple[Check, str]] = None
    try:
        for check in checks:
            _run_and_log(db, check, format_params, log, results)
    except SilentCheckError as exc:
        broken = (checks[len(results)], str(exc.__cause__))
        raise
    finally:
        # Only GitLab reads the report; a local run has the log.
        if os.environ.get("CI") == "true":
            write_report(report_path, f"{tool}.{ags}", [(r.check, r.violations, r.passed) for r in results], broken)
            log.info("%s Report written to %s", _LOG_PREFIX, report_path)

    failed = [r for r in results if not r.passed]
    log.info(
        "%s Finished for AGS %s: %d passed, %d flagged",
        _LOG_PREFIX,
        ags,
        len(results) - len(failed),
        len(failed),
    )

    failed_errors = [r.check.name for r in failed if r.check.is_error]
    if failed_errors:
        raise SilentCheckError(f"error check(s) failed for AGS {ags}: {', '.join(failed_errors)}")
    return results
