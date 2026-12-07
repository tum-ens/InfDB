"""SILENT_CHECKS on/off behaviour of the data-quality check runner of both tools."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ["infdb-basedata-buildings", "infdb-basedata-ways"]


def load_runner(tool: str) -> ModuleType:
    """Imports ``tools/<tool>/checks/run_checks.py`` as part of a private package."""
    package_dir = ROOT / "tools" / tool / "checks"
    package = "silent_" + tool.replace("-", "_")
    if package not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            package, package_dir / "__init__.py", submodule_search_locations=[str(package_dir)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[package] = module
        spec.loader.exec_module(module)
    return importlib.import_module(f"{package}.run_checks")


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


def make_checks(module: ModuleType) -> list[Any]:
    check = module.Check if hasattr(module, "Check") else None
    assert check is not None
    return [
        check(
            name="a_warn",
            tool="t",
            severity="warn",
            description="",
            threshold=0,
            owner="",
            sql="SELECT 'a_warn' WHERE ags='{ags}'",
            file_name="a.sql",
        ),
        check(
            name="b_error",
            tool="t",
            severity="error",
            description="",
            threshold=0,
            owner="",
            sql="SELECT 'b_error' WHERE ags='{ags}'",
            file_name="b.sql",
        ),
    ]


@pytest.fixture(params=TOOLS)
def runner(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = load_runner(request.param)
    monkeypatch.setattr(module, "load_checks", lambda: make_checks(module))
    return module


LOG = logging.getLogger("silent-checks-test")
PARAMS = {"ags": "09780139", "output_schema": "basedata"}


@pytest.mark.parametrize("value", [None, "off", "OFF", ""])
def test_off_or_unset_runs_nothing(runner: ModuleType, monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("SILENT_CHECKS", raising=False)
    else:
        monkeypatch.setenv("SILENT_CHECKS", value)
    db = FakeDb({"b_error": 5})
    assert runner.run_checks(db, PARAMS, LOG) == []
    assert db.queries == []


@pytest.mark.parametrize("value", ["strcit", "true", "1", "warn"])
def test_unknown_value_fails_closed(runner: ModuleType, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SILENT_CHECKS", value)
    with pytest.raises(ValueError, match="SILENT_CHECKS"):
        runner.run_checks(FakeDb({}), PARAMS, LOG)


def test_on_passes_when_nothing_is_flagged(runner: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    db = FakeDb({})
    results = runner.run_checks(db, PARAMS, LOG)
    assert [r.passed for r in results] == [True, True]
    assert len(db.queries) == 2


def test_on_only_logs_a_flagged_warn_check(
    runner: ModuleType, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        results = runner.run_checks(FakeDb({"a_warn": 3}), PARAMS, LOG)
    assert [r.passed for r in results] == [False, True]
    assert "WARN name=a_warn" in caplog.text


def test_on_raises_for_a_failed_error_check(runner: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(runner.SilentCheckError, match="b_error"):
        runner.run_checks(FakeDb({"b_error": 1}), PARAMS, LOG)


def test_on_raises_when_a_check_cannot_run(runner: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILENT_CHECKS", "on")
    with pytest.raises(runner.SilentCheckError, match="a_warn could not run"):
        runner.run_checks(FakeDb({}, broken="a_warn"), PARAMS, LOG)


@pytest.mark.parametrize("tool", TOOLS)
def test_compose_defaults_to_off(tool: str) -> None:
    compose = (ROOT / "tools" / tool / "compose.yml").read_text(encoding="utf-8")
    assert "SILENT_CHECKS: ${SILENT_CHECKS:-off}" in compose


def test_weekend_phase_5_turns_the_checks_on() -> None:
    script = (ROOT / "tests/ci/weekend_deep_e2e.sh").read_text(encoding="utf-8")
    phase_5 = script.split("# PHASE 5:", 1)[1]
    assert "export SILENT_CHECKS=on" in phase_5
    # Only Phase 5 enables the checks; other pipelines must not.
    assert script.count("SILENT_CHECKS=on") == 1
    for other in ("readme_demo_e2e.sh", "readme_install_e2e.sh"):
        assert "SILENT_CHECKS" not in (ROOT / "tests/ci" / other).read_text(encoding="utf-8")
