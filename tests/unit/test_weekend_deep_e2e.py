"""Unit tests for the weekend deep E2E suite, plausibility validator, and .gitlab-ci.yml wiring."""

from __future__ import annotations

import dataclasses
import importlib.util
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
VALIDATOR_PATH = REPO_ROOT / "tests" / "ci" / "check_weekend_plausibility.py"
SCRIPT_PATH = REPO_ROOT / "tests" / "ci" / "weekend_deep_e2e.sh"
TOOLS_SH_PATH = REPO_ROOT / "tools" / "tools.sh"

_NON_JOB_KEYS = {"workflow", "variables", "default", "cache", "stages", "include", "image", "services"}


def _load_validator():
    spec = importlib.util.spec_from_file_location("check_weekend_plausibility", VALIDATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _eval_rule_if(expr: str, env: dict[str, str]) -> bool:
    """Fail-closed evaluator for GitLab CI `if:` expressions used in .gitlab-ci.yml."""
    for unsupported in ("&&", "!=", "=~", "!~", "(", ")"):
        if unsupported in expr:
            raise AssertionError(f"Unsupported GitLab CI rule operator {unsupported!r} in {expr!r}")
    if "||" in expr:
        return any(_eval_rule_if(part.strip(), env) for part in expr.split("||"))
    if "==" in expr:
        lhs, rhs = (part.strip() for part in expr.split("==", 1))
        lhs_val = env.get(lhs.lstrip("$"), "") if lhs.startswith("$") else lhs.strip("\"'")
        rhs_val = env.get(rhs.lstrip("$"), "") if rhs.startswith("$") else rhs.strip("\"'")
        return lhs_val == rhs_val
    raise AssertionError(f"Unsupported GitLab CI rule expression: {expr!r}")


def _evaluate_job_when(rules: list[dict[str, Any]] | None, env: dict[str, str]) -> str:
    """Return the effective GitLab `when` outcome for a job's rules list under `env`."""
    if rules is None:
        return "on_success"
    for rule in rules:
        if "if" in rule:
            if _eval_rule_if(rule["if"], env):
                return str(rule.get("when", "on_success"))
            continue
        if "changes" in rule:
            continue
        return str(rule.get("when", "on_success"))
    return "never"


def test_parse_phases_handles_all_subsets_and_rejects_invalid() -> None:
    mod = _load_validator()
    assert mod.parse_phases("all") == [1, 2, 3, 4, 5]
    assert mod.parse_phases("") == [1, 2, 3, 4, 5]
    assert mod.parse_phases("4, 1, 4, 2") == [1, 2, 4]

    with pytest.raises(ValueError, match="Unknown weekend phase"):
        mod.parse_phases("1,6")
    with pytest.raises(ValueError, match="Invalid weekend phase"):
        mod.parse_phases("one")


def test_evaluate_ags_metrics_accepts_plausible_and_catches_violations() -> None:
    mod = _load_validator()
    good = mod.AgsMetrics(
        ags="09185149",
        building_count=4200,
        invalid_building_geoms=0,
        nonpositive_floor_area_rows=0,
        demand_row_count=4200,
        invalid_demand_rows=0,
        median_specific_heat_kwh_m2_a=135.5,
        lhd_segment_count=650,
        invalid_lhd_rows=0,
        total_heat_demand_kwh_a=120_000_000.0,
        median_lhd_kwh_m_a=820.0,
    )
    assert mod.evaluate_ags_metrics(good) == []

    bad = mod.AgsMetrics(
        ags="09185149",
        building_count=0,
        invalid_building_geoms=3,
        nonpositive_floor_area_rows=2,
        demand_row_count=0,
        invalid_demand_rows=1,
        median_specific_heat_kwh_m2_a=math.nan,
        lhd_segment_count=0,
        invalid_lhd_rows=4,
        total_heat_demand_kwh_a=-5.0,
        median_lhd_kwh_m_a=0.1,
    )
    errors = mod.evaluate_ags_metrics(bad)
    assert len(errors) == 10

    # Anti-false-green: severe downstream output loss (100/4200 buildings) must fail even with plausible medians.
    partial_loss = dataclasses.replace(good, demand_row_count=100)
    loss_errors = mod.evaluate_ags_metrics(partial_loss)
    assert any("demand coverage ratio" in err for err in loss_errors)


def test_query_ags_metrics_uses_real_ro_heat_schema_and_floor_number() -> None:
    mod = _load_validator()
    executed_sql: list[str] = []
    responses = [
        (100, 0),
        (0,),
        (100, 0, 140.0),
        (50, 0, 500_000.0, 650.0),
    ]

    class FakeCursor:
        def __enter__(self) -> FakeCursor:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str, params: tuple[Any, ...]) -> None:
            assert params == ("09185149",)
            executed_sql.append(sql)

        def fetchone(self) -> tuple[Any, ...]:
            return responses.pop(0)

    class FakeConn:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

    metrics = mod.query_ags_metrics(FakeConn(), "09185149")
    assert metrics.building_count == 100
    assert metrics.median_specific_heat_kwh_m2_a == 140.0

    combined_sql = "\n".join(executed_sql)
    assert "building_objectid" in combined_sql
    assert "b.objectid = s.building_objectid" in combined_sql
    assert "s.floor_area * s.floor_number" in combined_sql
    assert "'NaN'::double precision" in combined_sql
    assert "s.building_id" not in combined_sql
    assert "s.gemeindeschluessel" not in combined_sql


def test_weekend_script_syntax_phase_catalogue_and_empty_extra_ags() -> None:
    for script in (SCRIPT_PATH, TOOLS_SH_PATH):
        syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert syntax.returncode == 0, f"{script}: {syntax.stderr}"

    listing = subprocess.run(["bash", str(SCRIPT_PATH), "--list-phases"], capture_output=True, text=True, check=True)
    for phase in ("1:", "2:", "3:", "4:", "5:"):
        assert phase in listing.stdout

    # Verify explicitly empty WEEKEND_EXTRA_AGS="" stays empty while unset falls back to default.
    extra_line = next(
        line for line in SCRIPT_PATH.read_text(encoding="utf-8").splitlines() if line.startswith("EXTRA_AGS=")
    )
    empty_out = subprocess.run(
        ["bash", "-c", f'{extra_line}; printf "%s" "$EXTRA_AGS"'],
        env={"WEEKEND_EXTRA_AGS": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    assert empty_out.stdout == ""

    default_out = subprocess.run(
        ["bash", "-c", f'{extra_line}; printf "%s" "$EXTRA_AGS"'],
        env={},
        capture_output=True,
        text=True,
        check=True,
    )
    assert default_out.stdout == "09780139"


@pytest.mark.parametrize(
    ("flags", "expected_auto_job"),
    [
        ({"WEEKEND_DEEP_E2E": "1"}, "weekend-deep-e2e"),
        ({"NIGHTLY_README_DISPATCH": "1"}, "nightly-readme-demo-dispatch"),
        ({"RUN_README_DEMO_E2E": "1"}, "readme-demo-e2e"),
        ({"WEEKEND_DEEP_E2E": "1", "NIGHTLY_README_DISPATCH": "1"}, "weekend-deep-e2e"),
        ({"WEEKEND_DEEP_E2E": "1", "RUN_README_DEMO_E2E": "1"}, "weekend-deep-e2e"),
        ({"NIGHTLY_README_DISPATCH": "1", "RUN_README_DEMO_E2E": "1"}, "nightly-readme-demo-dispatch"),
        (
            {"WEEKEND_DEEP_E2E": "1", "NIGHTLY_README_DISPATCH": "1", "RUN_README_DEMO_E2E": "1"},
            "weekend-deep-e2e",
        ),
    ],
)
def test_gitlab_ci_special_flag_precedence_selects_exactly_one_job(
    flags: dict[str, str],
    expected_auto_job: str,
) -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    env = {
        "CI_COMMIT_BRANCH": "develop",
        "CI_DEFAULT_BRANCH": "develop",
        "CI_PIPELINE_SOURCE": "schedule",
        **flags,
    }
    auto_jobs = []
    for name, cfg in ci.items():
        if name.startswith(".") or name in _NON_JOB_KEYS or not isinstance(cfg, dict):
            continue
        if "extends" in cfg:
            raise AssertionError(f"Job {name!r} uses `extends`, which must be resolved explicitly in rule tests")
        outcome = _evaluate_job_when(cfg.get("rules"), env)
        if outcome == "on_success":
            auto_jobs.append(name)
        elif outcome != "never":
            pytest.fail(f"Job {name!r} returned unexpected when={outcome!r} under flags {flags}")

    assert auto_jobs == [expected_auto_job]


def test_gitlab_ci_default_push_keeps_weekend_manual() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    env = {
        "CI_COMMIT_BRANCH": "develop",
        "CI_DEFAULT_BRANCH": "develop",
        "CI_PIPELINE_SOURCE": "push",
    }
    assert _evaluate_job_when(ci["weekend-deep-e2e"]["rules"], env) == "manual"
    assert _evaluate_job_when(ci["readme-demo-e2e"]["rules"], env) == "manual"
    assert _evaluate_job_when(ci["nightly-readme-demo-dispatch"]["rules"], env) == "never"
    assert _evaluate_job_when(ci["test"]["rules"], env) == "on_success"


def test_gitlab_ci_weekend_job_configuration() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["weekend-deep-e2e"]
    assert job["stage"] == "test"
    assert job["resource_group"] == "infdb-docker-e2e"
    assert job["interruptible"] is False
    assert job["timeout"] == "6h"
    assert any("weekend_deep_e2e.sh --cleanup-only" in line for line in job["after_script"])
    assert "weekend-e2e-report.json" in job["artifacts"]["paths"]
