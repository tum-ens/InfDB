"""Unit tests for the weekend deep E2E suite, plausibility validator, and .gitlab-ci.yml wiring."""

from __future__ import annotations

import dataclasses
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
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

    # ro-heat only models buildings with building_type IS NOT NULL (auxiliary/untyped buildings are skipped).
    with_untyped = dataclasses.replace(good, building_count=13970, typed_building_count=7357, demand_row_count=7357)
    assert mod.evaluate_ags_metrics(with_untyped) == []

    typed_loss = dataclasses.replace(with_untyped, demand_row_count=100)
    assert any("demand coverage ratio" in err for err in mod.evaluate_ags_metrics(typed_loss))

    zero_typed = dataclasses.replace(with_untyped, typed_building_count=0, demand_row_count=0)
    assert any("typed buildings" in err for err in mod.evaluate_ags_metrics(zero_typed))

    # Anti-false-green: severe upstream loss of building_type classification must fail
    # even if 100% of remaining typed buildings have demand.
    collapsed_typing = dataclasses.replace(with_untyped, typed_building_count=10, demand_row_count=10)
    assert any("typed building ratio" in err for err in mod.evaluate_ags_metrics(collapsed_typing))


def test_query_ags_metrics_uses_real_ro_heat_schema_and_floor_number() -> None:
    mod = _load_validator()
    executed_sql: list[str] = []
    responses = [
        (100, 0, 60),
        (0,),
        (60, 0, 140.0),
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
    assert metrics.typed_building_count == 60
    assert metrics.demand_row_count == 60
    assert metrics.median_specific_heat_kwh_m2_a == 140.0

    assert len(executed_sql) == 4
    # Query 0: basedata.buildings (no table alias)
    assert "FROM basedata.buildings" in executed_sql[0]
    assert "count(*)::bigint" in executed_sql[0]
    assert "building_type IS NOT NULL" in executed_sql[0]
    assert not any(alias in executed_sql[0] for alias in ("b.", "s.", "d."))
    # Query 1: ro_heat.buildings_refurbished_status s JOIN basedata.buildings b
    assert "FROM ro_heat.buildings_refurbished_status s" in executed_sql[1]
    assert "d." not in executed_sql[1]
    # Query 2: ro_heat.annual_heating_demand d JOIN s JOIN b
    assert "FROM ro_heat.annual_heating_demand d" in executed_sql[2]
    assert "count(DISTINCT d.building_objectid)" in executed_sql[2]
    # Query 3: linear_heat_density.linear_heat_density (no table alias)
    assert "FROM linear_heat_density.linear_heat_density" in executed_sql[3]
    assert "count(*)::bigint" in executed_sql[3]
    assert not any(alias in executed_sql[3] for alias in ("b.", "s.", "d."))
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


def test_weekend_script_uses_disposable_import_volume_by_default() -> None:
    script = (REPO_ROOT / "tests/ci/weekend_deep_e2e.sh").read_text(encoding="utf-8")
    assert 'VOLUME="infdb-ci-${RUN_ID}-weekend-import-data"' in script
    assert 'PGOSM_VOLUME="infdb-ci-${RUN_ID}-weekend-pgosm-data"' in script
    assert "infdb-ci-demo-import-cache" not in script
    assert '"import_volume_disposable": import_volume_disposable == "1"' in script


def _write_docker_stub(tmp_path: Path, body: str) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log_file = tmp_path / "docker.log"
    stub = bin_dir / "docker"
    stub.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(log_file)!r}\n{body}\n", encoding="utf-8")
    stub.chmod(0o755)
    return bin_dir, log_file


def test_weekend_schedule_rejects_shared_import_volume_override_without_docker(tmp_path: Path) -> None:
    bin_dir, log_file = _write_docker_stub(tmp_path, "exit 97")
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "CI_PIPELINE_SOURCE": "schedule",
        "CI_DEMO_IMPORT_VOLUME": "infdb-ci-shared-cache",
    }
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "tests/ci/weekend_deep_e2e.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.returncode != 97
    assert "fresh disposable import volume" in (proc.stdout + proc.stderr)
    assert not log_file.exists()


def test_weekend_manual_override_requires_ci_prefix_without_docker(tmp_path: Path) -> None:
    bin_dir, log_file = _write_docker_stub(tmp_path, "exit 97")
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "CI_PIPELINE_SOURCE": "web",
        "CI_DEMO_IMPORT_VOLUME": "infdb-import-data",
    }
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "tests/ci/weekend_deep_e2e.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.returncode != 97
    assert "must start with 'infdb-ci-'" in (proc.stdout + proc.stderr)
    assert not log_file.exists()


def test_weekend_cleanup_only_respects_volume_ownership_labels_and_retry(tmp_path: Path) -> None:
    run_id = "4242"
    work = Path(tempfile.mkdtemp(prefix="infdb-ci-e2e-test-cleanup-", dir=Path("/").joinpath("tmp")))
    report = tmp_path / "report.json"
    try:
        (work / ".infdb-ci-e2e-owner").write_text(f"{run_id}\n", encoding="utf-8")
        # Stub tracks existing volumes and their infdb.ci.run_id labels via files.
        state_dir = tmp_path / "vols"
        state_dir.mkdir()
        (state_dir / f"infdb-ci-{run_id}-weekend-import-data").write_text(run_id, encoding="utf-8")
        (state_dir / f"infdb-ci-{run_id}-weekend-pgosm-data").write_text("other-run", encoding="utf-8")
        (state_dir / f"infdb-ci-{run_id}-weekend-uv-cache").write_text(run_id, encoding="utf-8")
        (state_dir / "infdb-ci-manual-shared").write_text(run_id, encoding="utf-8")

        stub_body = f"""
STATE={str(state_dir)!r}
if [ "$1" = "volume" ] && [ "$2" = "inspect" ]; then
  if [ "$3" = "-f" ]; then
    vol="$5"
    [ -f "$STATE/$vol" ] || exit 1
    cat "$STATE/$vol"
    exit 0
  fi
  [ -f "$STATE/$3" ] && exit 0 || exit 1
fi
if [ "$1" = "volume" ] && [ "$2" = "rm" ]; then
  vol="$4"
  if [ "${{FAIL_RM_VOL:-}}" = "$vol" ]; then
    exit 1
  fi
  rm -f "$STATE/$vol"
  exit 0
fi
exit 0
"""
        bin_dir, log_file = _write_docker_stub(tmp_path, stub_body)
        base_env = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "CI_JOB_ID": run_id,
            "CI_WEEKEND_E2E_WORKDIR": str(work),
            "CI_WEEKEND_E2E_REPORT": str(report),
        }

        # 1. Simulate a failed removal of import-data (without CI=true):
        #    owner file MUST stay so after_script can retry, and daemon-wide network prune must NOT run locally.
        proc1 = subprocess.run(
            ["bash", str(REPO_ROOT / "tests/ci/weekend_deep_e2e.sh"), "--cleanup-only"],
            env={**base_env, "FAIL_RM_VOL": f"infdb-ci-{run_id}-weekend-import-data"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc1.returncode != 0
        assert (work / ".infdb-ci-e2e-owner").exists()
        # Unowned pgosm volume must NEVER be removed even though workdir is owned.
        assert (state_dir / f"infdb-ci-{run_id}-weekend-pgosm-data").exists()
        # Owned uv-cache was removed.
        assert not (state_dir / f"infdb-ci-{run_id}-weekend-uv-cache").exists()
        log_after_local = log_file.read_text(encoding="utf-8")
        assert f"label=com.docker.compose.project=ci-{run_id}-consumer-fdw" in log_after_local
        assert "network prune -f" not in log_after_local

        # 2. Retry under CI=true succeeds, removes owned import-data & workdir, prunes unused networks,
        #    and keeps manual override untouched.
        proc2 = subprocess.run(
            ["bash", str(REPO_ROOT / "tests/ci/weekend_deep_e2e.sh"), "--cleanup-only"],
            env={**base_env, "CI": "true"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc2.returncode == 0
        assert not (state_dir / f"infdb-ci-{run_id}-weekend-import-data").exists()
        assert (state_dir / f"infdb-ci-{run_id}-weekend-pgosm-data").exists()
        assert (state_dir / "infdb-ci-manual-shared").exists()
        assert not work.exists()
        log_text = log_file.read_text(encoding="utf-8")
        assert f"volume rm -f infdb-ci-{run_id}-weekend-import-data" in log_text
        assert "volume rm -f infdb-ci-manual-shared" not in log_text
        assert "network prune -f" in log_text
    finally:
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)


def test_weekend_script_scopes_fdw_setup_project_and_prunes_unused_networks() -> None:
    text = SCRIPT_PATH.read_text(encoding="utf-8")
    assert 'if [ "${CI:-}" = "true" ]; then' in text
    assert "docker network prune -f" in text
    assert text.count("prune_unused_ci_networks") >= 3
    assert 'fdw_proj="${BASE_NAME}-fdw"' in text
    expected_run = (
        'docker compose -p "${fdw_proj}" -f services/infdb-import/compose.yml '
        "--profile fdw-setup run --rm infdb-fdw-setup"
    )
    assert expected_run in text
    assert "--profile fdw-setup down --remove-orphans" in text


def test_weekend_script_provides_docker_psql_fallback_for_stage_scripts() -> None:
    text = SCRIPT_PATH.read_text(encoding="utf-8")
    assert "ensure_host_psql()" in text
    assert (
        'exec docker run --rm -i --network host -e PGPASSWORD -e PGSSLMODE -e PGOPTIONS "${pg_image}" psql "\\$@"'
        in text
    )
    assert text.index("ensure_host_psql\n") < text.index("scripts/prepare_ags_stage.py")


def test_weekend_script_updated_builds_query_is_single_statement() -> None:
    text = SCRIPT_PATH.read_text(encoding="utf-8")
    start = text.index('updated_builds=$(psql_instance consumer "')
    end = text.index('")', start)
    captured_sql = text[start:end]
    assert "INSERT INTO infdb_metadata.linear_stage_validations" not in captured_sql
    assert "SELECT count(*) FROM upd;" in captured_sql


def test_tools_sql_temp_tables_use_temp_keyword() -> None:
    block_comments = re.compile(r"/\*.*?\*/", re.DOTALL)
    line_comments = re.compile(r"--[^\n]*")
    pattern = re.compile(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(temp_[a-zA-Z0-9_]+)", re.IGNORECASE)
    offenders: list[str] = []
    for sql_file in sorted((REPO_ROOT / "tools").rglob("*.sql")):
        cleaned = line_comments.sub("", block_comments.sub("", sql_file.read_text(encoding="utf-8")))
        for match in pattern.finditer(cleaned):
            offenders.append(f"{sql_file.relative_to(REPO_ROOT)}: {match.group(0)}")
    assert offenders == [], "Intermediate temp_* tables must use CREATE TEMP TABLE:\n" + "\n".join(offenders)
