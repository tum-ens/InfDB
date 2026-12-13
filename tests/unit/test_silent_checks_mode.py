"""SILENT_CHECKS on/off behaviour of the shared data-quality check runner and its wiring into the tools."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pyinfdb.checks import SilentCheckError, run_checks

ROOT = Path(__file__).resolve().parents[2]
# Every tool (and the tool template) that ships checks.
TOOLS = sorted(path.parents[1].name for path in (ROOT / "tools").glob("*/checks/sql"))

LOG = logging.getLogger("silent-checks-test")
PARAMS = {"ags": "09780139", "output_schema": "basedata"}


class FakeDb:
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


@pytest.fixture
def sql_dir(tmp_path: Path) -> str:
    for name, severity in (("a_warn", "warn"), ("b_error", "error")):
        (tmp_path / f"{name}.sql").write_text(
            f"-- name: {name}\n-- severity: {severity}\nSELECT '{name}' WHERE ags='{{ags}}'\n", encoding="utf-8"
        )
    return str(tmp_path)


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


def test_the_template_ships_the_checks_folder() -> None:
    assert "_framework" in TOOLS


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_with_checks_runs_them_and_defaults_to_off(tool: str) -> None:
    tool_dir = ROOT / "tools" / tool
    assert "run_checks(db, format_params, log)" in (tool_dir / "main.py").read_text(encoding="utf-8")
    assert "${SILENT_CHECKS:-off}" in (tool_dir / "compose.yml").read_text(encoding="utf-8")


def test_weekend_phase_5_turns_the_checks_on() -> None:
    script = (ROOT / "tests/ci/weekend_deep_e2e.sh").read_text(encoding="utf-8")
    phase_5 = script.split("# PHASE 5:", 1)[1]
    assert "export SILENT_CHECKS=on" in phase_5
    # Only Phase 5 enables the checks; other pipelines must not.
    assert script.count("SILENT_CHECKS=on") == 1
    for other in ("readme_demo_e2e.sh", "readme_install_e2e.sh"):
        assert "SILENT_CHECKS" not in (ROOT / "tests/ci" / other).read_text(encoding="utf-8")
