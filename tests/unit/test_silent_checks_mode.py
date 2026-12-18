"""SILENT_CHECKS on/off behaviour of the shared data-quality check runner and its wiring into the tools."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from defusedxml.ElementTree import parse
from pyinfdb.checks import SilentCheckError, load_checks, run_checks

ROOT = Path(__file__).resolve().parents[2]
# Every tool (and the tool template) that ships checks.
TOOLS = sorted(path.parents[1].name for path in (ROOT / "tools").glob("*/checks/sql"))

LOG = logging.getLogger("silent-checks-test")
PARAMS = {"ags": "09780139", "output_schema": "basedata"}


class Formatting:
    """Fills the placeholders as InfdbClient.format_sql does for a single input schema."""

    def format_sql(self, sql: str, format_params: dict[str, object]) -> str:
        return sql.format(**format_params)


class FakeDb(Formatting):
    """Returns ``rows_by_marker[marker]`` rows for the query that contains ``marker``."""

    def __init__(self, rows_by_marker: dict[str, int], broken: str | None = None) -> None:
        self.rows_by_marker = rows_by_marker
        self.broken = broken
        self.queries: list[str] = []

    def execute_query(self, sql: str) -> list[tuple[int]]:
        self.queries.append(sql)
        if self.broken and self.broken in sql:
            raise RuntimeError("relation does not exist")
        for marker, count in self.rows_by_marker.items():
            if marker in sql:
                return [(i,) for i in range(count)]
        return []


@pytest.fixture(autouse=True)
def outside_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """The test job itself runs with ``CI=true``; each test decides whether it is in CI."""
    monkeypatch.delenv("CI", raising=False)


@pytest.fixture
def sql_dir(tmp_path: Path) -> str:
    directory = tmp_path / "sql"
    directory.mkdir()
    for name, severity in (("a_warn", "warn"), ("b_error", "error")):
        (directory / f"{name}.sql").write_text(
            f"-- name: {name}\n-- tool: demo\n-- severity: {severity}\nSELECT '{name}' WHERE ags='{{ags}}'\n",
            encoding="utf-8",
        )
    return str(directory)


def read_report(sql_dir: str) -> ET.Element:
    root = parse(Path(sql_dir).parent / "reports" / "demo_09780139.xml").getroot()
    assert root is not None
    return root


def outcomes(report: ET.Element) -> dict[str, list[str]]:
    return {case.attrib["name"]: [child.tag for child in case] for case in report}


@pytest.mark.parametrize("value", [None, "off", "OFF", ""])
def test_off_or_unset_runs_nothing(sql_dir: str, monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("SILENT_CHECKS", raising=False)
    else:
        monkeypatch.setenv("SILENT_CHECKS", value)
    db = FakeDb({"b_error": 5})
    assert run_checks(db, PARAMS, LOG, sql_dir) == []
    assert db.queries == []


@pytest.mark.parametrize("value", ["strcit", "true", "1", "warn"])
def test_unknown_value_fails_closed(sql_dir: str, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SILENT_CHECKS", value)
    with pytest.raises(ValueError, match="SILENT_CHECKS"):
        run_checks(FakeDb({}), PARAMS, LOG, sql_dir)


def test_on_passes_when_nothing_is_flagged(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    db = FakeDb({})
    results = run_checks(db, PARAMS, LOG, sql_dir)
    assert [r.passed for r in results] == [True, True]
    assert len(db.queries) == 2


def test_on_only_logs_a_flagged_warn_check(
    sql_dir: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        results = run_checks(FakeDb({"a_warn": 3}), PARAMS, LOG, sql_dir)
    assert [r.passed for r in results] == [False, True]
    assert "WARN name=a_warn" in caplog.text


def test_on_raises_for_a_failed_error_check(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="b_error"):
        run_checks(FakeDb({"b_error": 1}), PARAMS, LOG, sql_dir)


def test_on_raises_when_a_check_cannot_run(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="a_warn could not run"):
        run_checks(FakeDb({}, broken="a_warn"), PARAMS, LOG, sql_dir)


def test_on_raises_when_the_check_directory_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="check directory not found"):
        run_checks(FakeDb({}), PARAMS, LOG, str(tmp_path / "nope"))


def test_report_marks_flagged_checks_of_both_severities(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SilentCheckError):
        run_checks(FakeDb({"a_warn": 2, "b_error": 1}), PARAMS, LOG, sql_dir)
    report = read_report(sql_dir)
    assert report.attrib["name"] == "silent-checks.demo.09780139"
    assert (report.attrib["tests"], report.attrib["failures"], report.attrib["errors"]) == ("2", "2", "0")
    assert outcomes(report) == {"[warn] a_warn": ["failure"], "[error] b_error": ["failure"]}


def test_report_is_written_when_a_check_cannot_run(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SilentCheckError):
        run_checks(FakeDb({}, broken="b_error"), PARAMS, LOG, sql_dir)
    report = read_report(sql_dir)
    assert (report.attrib["tests"], report.attrib["errors"]) == ("2", "1")
    assert outcomes(report) == {"[warn] a_warn": [], "[error] b_error": ["error"]}


def test_the_remaining_checks_still_run_after_a_check_cannot_run(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    monkeypatch.setenv("CI", "true")
    db = FakeDb({"b_error": 1}, broken="a_warn")
    with pytest.raises(SilentCheckError) as raised:
        run_checks(db, PARAMS, LOG, sql_dir)
    assert len(db.queries) == 2  # a_warn is broken, b_error ran anyway
    assert "a_warn could not run" in str(raised.value)
    assert "error check(s) failed for AGS 09780139: b_error" in str(raised.value)
    assert outcomes(read_report(sql_dir)) == {"[warn] a_warn": ["error"], "[error] b_error": ["failure"]}


def test_every_check_that_cannot_run_is_reported(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SilentCheckError):
        run_checks(FakeDb({}, broken="WHERE"), PARAMS, LOG, sql_dir)
    report = read_report(sql_dir)
    assert (report.attrib["tests"], report.attrib["errors"]) == ("2", "2")
    assert outcomes(report) == {"[warn] a_warn": ["error"], "[error] b_error": ["error"]}


def test_no_report_when_off(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "off")
    monkeypatch.setenv("CI", "true")
    run_checks(FakeDb({}), PARAMS, LOG, sql_dir)
    assert not (Path(sql_dir).parent / "reports").exists()


def test_no_report_outside_ci(sql_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    run_checks(FakeDb({}), PARAMS, LOG, sql_dir)
    assert not (Path(sql_dir).parent / "reports").exists()


def test_weekend_job_publishes_the_reports() -> None:
    script = (ROOT / "tests/ci/weekend_deep_e2e.sh").read_text(encoding="utf-8")
    cleanup = script.split("cleanup() {", 1)[1]
    assert cleanup.index("checks/reports/*.xml") < cleanup.index("remove_instances central")
    ci = (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "junit: silent-checks-reports/*.xml" in ci


class RowsDb(Formatting):
    """Returns ``violations`` rows that carry ``total`` in a column of that name."""

    def __init__(self, violations: int, total: int, column: str = "total") -> None:
        self.rows = [(i, total) for i in range(violations)]
        self.cur = SimpleNamespace(description=[("id",), (column,)])

    def execute_query(self, sql: str) -> list[tuple[int, int]]:
        return self.rows


def write_check(directory: Path, threshold: str, severity: str = "error") -> str:
    (directory / "share.sql").write_text(
        f"-- name: share\n-- tool: demo\n-- severity: {severity}\n-- threshold: {threshold}\nSELECT 1\n",
        encoding="utf-8",
    )
    return str(directory)


@pytest.mark.parametrize("violations", [0, 1, 10])
def test_threshold_accepts_violations_up_to_that_percentage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, violations: int
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    [result] = run_checks(RowsDb(violations, 100), PARAMS, LOG, write_check(tmp_path, "10"))
    assert result.passed


@pytest.mark.parametrize(("violations", "passed"), [(2, True), (3, False)])
def test_threshold_accepts_decimals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, violations: int, passed: bool
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    directory = write_check(tmp_path, "0.2")
    if passed:
        assert run_checks(RowsDb(violations, 1000), PARAMS, LOG, directory)[0].passed
    else:
        with pytest.raises(SilentCheckError, match="share"):
            run_checks(RowsDb(violations, 1000), PARAMS, LOG, directory)


def test_threshold_fails_above_that_percentage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="share"):
        run_checks(RowsDb(11, 100), PARAMS, LOG, write_check(tmp_path, "10"))


@pytest.mark.parametrize(("column", "total"), [("other", 100), ("total", 3)])
def test_threshold_needs_a_plausible_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, column: str, total: int
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="could not run"):
        run_checks(RowsDb(5, total, column), PARAMS, LOG, write_check(tmp_path, "10"))


def test_the_first_violating_rows_are_logged_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    monkeypatch.setenv("CI", "true")
    directory = write_check(tmp_path, "1")
    with caplog.at_level(logging.WARNING, logger=LOG.name), pytest.raises(SilentCheckError):
        run_checks(RowsDb(8, 100), PARAMS, LOG, directory)
    # five of the eight rows, with their column names
    assert caplog.text.count("violating row:") == 5
    assert "violating row: id=0, total=100" in caplog.text and "id=5" not in caplog.text
    failure = read_report(directory).find("./testcase/failure")
    assert failure is not None and failure.text is not None
    assert failure.text.splitlines()[0] == "id=0, total=100" and len(failure.text.splitlines()) == 5


def test_threshold_needs_the_total_column_also_without_a_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="needs a column 'total'"):
        run_checks(RowsDb(0, 0, column="other"), PARAMS, LOG, write_check(tmp_path, "10"))
    [result] = run_checks(RowsDb(0, 0), PARAMS, LOG, write_check(tmp_path, "10"))
    assert result.passed and result.violations == 0


@pytest.mark.parametrize("severity", ["err", "warning", "errors", "fatal", ""])
def test_unknown_severity_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, severity: str) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="severity must be one of"):
        run_checks(FakeDb({}), PARAMS, LOG, write_check(tmp_path, "0", severity))


@pytest.mark.parametrize("threshold", ["100.5", "101", "-1", "ten", "", ".5", "1,5"])
def test_invalid_threshold_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, threshold: str) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(SilentCheckError, match="threshold must be a number from 0 to 100"):
        run_checks(FakeDb({}), PARAMS, LOG, write_check(tmp_path, threshold))


@pytest.mark.parametrize("tool", TOOLS)
def test_check_headers_of_every_tool_are_valid(tool: str) -> None:
    load_checks(str(ROOT / "tools" / tool / "checks" / "sql"))


def test_all_tools_ship_the_same_template() -> None:
    bodies = {
        re.sub(r"^-- tool: .*$", "", path.read_text(encoding="utf-8"), flags=re.M)
        for path in (ROOT / "tools").glob("*/checks/sql/00_silent_check_template.sql")
    }
    assert len(bodies) == 1


def test_the_template_ships_the_checks_folder() -> None:
    assert "_framework" in TOOLS


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_with_checks_runs_them_and_defaults_to_off(tool: str) -> None:
    tool_dir = ROOT / "tools" / tool
    assert "run_checks(" in (tool_dir / "main.py").read_text(encoding="utf-8")
    compose = (tool_dir / "compose.yml").read_text(encoding="utf-8")
    assert "${SILENT_CHECKS:-off}" in compose
    assert "${CI:-false}" in compose


def test_weekend_phase_5_turns_the_checks_on() -> None:
    script = (ROOT / "tests/ci/weekend_deep_e2e.sh").read_text(encoding="utf-8")
    phase_5 = script.split("# PHASE 5:", 1)[1]
    assert "export SILENT_CHECKS=on" in phase_5
    # Only Phase 5 enables the checks; other pipelines must not.
    assert script.count("SILENT_CHECKS=on") == 1
    for other in ("readme_demo_e2e.sh", "readme_install_e2e.sh"):
        assert "SILENT_CHECKS" not in (ROOT / "tests/ci" / other).read_text(encoding="utf-8")
