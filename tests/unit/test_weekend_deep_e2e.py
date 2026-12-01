"""Unit tests for the weekend deep E2E suite, plausibility validator, and .gitlab-ci.yml wiring."""

from __future__ import annotations

import importlib.util
import math
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
VALIDATOR_PATH = REPO_ROOT / "tests" / "ci" / "check_weekend_plausibility.py"
SCRIPT_PATH = REPO_ROOT / "tests" / "ci" / "weekend_deep_e2e.sh"


def _load_validator():
    spec = importlib.util.spec_from_file_location("check_weekend_plausibility", VALIDATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


def test_weekend_script_syntax_and_phase_catalogue() -> None:
    syntax = subprocess.run(["bash", "-n", str(SCRIPT_PATH)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    listing = subprocess.run(["bash", str(SCRIPT_PATH), "--list-phases"], capture_output=True, text=True, check=True)
    for phase in ("1:", "2:", "3:", "4:", "5:"):
        assert phase in listing.stdout


def test_gitlab_ci_isolates_weekend_deep_e2e_job() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    job = ci["weekend-deep-e2e"]
    assert job["stage"] == "test"
    assert job["resource_group"] == "infdb-docker-e2e"
    assert job["interruptible"] is False
    assert job["timeout"] == "6h"
    assert any("weekend_deep_e2e.sh --cleanup-only" in line for line in job["after_script"])

    rules = job["rules"]
    assert {"if": '$WEEKEND_DEEP_E2E == "1"', "when": "on_success"} in rules
    assert {"if": '$NIGHTLY_README_DISPATCH == "1"', "when": "never"} in rules
    assert {"if": '$RUN_README_DEMO_E2E == "1"', "when": "never"} in rules

    # Normal, install-E2E, demo-E2E, docs-build, and pages jobs must not run when WEEKEND_DEEP_E2E=1.
    for other in ("setup", "test", "readme-install-e2e", "readme-demo-e2e", "docs-build", "pages"):
        other_rules = ci[other]["rules"]
        assert {"if": '$WEEKEND_DEEP_E2E == "1"', "when": "never"} in other_rules, (
            f"Job {other!r} must skip when WEEKEND_DEEP_E2E == '1'"
        )
