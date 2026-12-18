"""Unit tests for the weekend deep E2E suite, plausibility validator, and .gitlab-ci.yml wiring."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PHASES_PATH = REPO_ROOT / "tests" / "ci" / "weekend_phases.py"
SCRIPT_PATH = REPO_ROOT / "tests" / "ci" / "weekend_deep_e2e.sh"
TOOLS_SH_PATH = REPO_ROOT / "tools" / "tools.sh"

_NON_JOB_KEYS = {"workflow", "variables", "default", "cache", "stages", "include", "image", "services"}


def _load_phases():
    spec = importlib.util.spec_from_file_location("weekend_phases", PHASES_PATH)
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
    mod = _load_phases()
    assert mod.parse_phases("all") == [1, 2, 3, 4, 5]
    assert mod.parse_phases("") == [1, 2, 3, 4, 5]
    assert mod.parse_phases("4, 1, 4, 2") == [1, 2, 4]

    with pytest.raises(ValueError, match="Unknown weekend phase"):
        mod.parse_phases("1,6")
    with pytest.raises(ValueError, match="Invalid weekend phase"):
        mod.parse_phases("one")


def test_parse_phases_command_line_is_what_the_weekend_script_calls() -> None:
    ok = subprocess.run(
        [sys.executable, str(PHASES_PATH), "--parse-phases", "4, 1, 4"], capture_output=True, text=True, check=True
    )
    assert ok.stdout.strip() == "1 4"
    bad = subprocess.run(
        [sys.executable, str(PHASES_PATH), "--parse-phases", "1,6"], capture_output=True, text=True, check=False
    )
    assert bad.returncode == 2
    assert "Unknown weekend phase" in bad.stderr
    assert "tests/ci/weekend_phases.py" in SCRIPT_PATH.read_text(encoding="utf-8")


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
    assert job["timeout"] == "60h"
    assert any("weekend_deep_e2e.sh --cleanup-only" in line for line in job["after_script"])
    assert "weekend-e2e-report.json" in job["artifacts"]["paths"]


def test_gitlab_ci_weekend_warning_exit_code_matches_script() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    match = re.search(r"^WARN_EXIT_CODE=(\d+)$", script, re.MULTILINE)
    assert match is not None
    assert ci["weekend-deep-e2e"]["allow_failure"] == {"exit_codes": int(match.group(1))}


def _count_warn_findings(report_dir: Path) -> int:
    """Run the script's count_warn_findings function on the XML reports in report_dir."""
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    function = re.search(r"^count_warn_findings\(\) \{.*?^\}$", script, re.MULTILINE | re.DOTALL)
    assert function is not None
    reports = sorted(str(path) for path in report_dir.glob("*.xml"))
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'PYTHON_BIN="{sys.executable}"\n{function.group(0)}\ncount_warn_findings "$@"',
            "bash",
            *reports,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip())


def _write_report(path: Path, outcomes: list[tuple[str, str, bool]]) -> None:
    from pyinfdb.checks.junit import write_report
    from pyinfdb.checks.metadata import Check

    checks = [
        (
            Check(
                name=name,
                tool="demo",
                severity=severity,
                description="demo check",
                threshold=Decimal(0),
                owner="test",
                sql="SELECT 1",
                file_name=f"{name}.sql",
            ),
            "1 row",
            passed,
            ["id=1"],
        )
        for name, severity, passed in outcomes
    ]
    write_report(str(path), "demo.00000000", checks)


def test_weekend_script_counts_only_flagged_warn_checks(tmp_path: Path) -> None:
    _write_report(
        tmp_path / "a.xml",
        [("warn_flagged", "warn", False), ("warn_ok", "warn", True), ("error_ok", "error", True)],
    )
    _write_report(tmp_path / "b.xml", [("warn_flagged_too", "warn", False)])
    assert _count_warn_findings(tmp_path) == 2


def test_weekend_script_counts_no_warn_findings_in_clean_reports(tmp_path: Path) -> None:
    _write_report(tmp_path / "a.xml", [("warn_ok", "warn", True), ("error_ok", "error", True)])
    assert _count_warn_findings(tmp_path) == 0


def test_weekend_phase_5_goes_on_after_a_failed_ags() -> None:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    function = re.search(r"^run_tools_linear_keep_going\(\) \{.*?^\}$", script, re.MULTILINE | re.DOTALL)
    assert function is not None
    # the stub ends the way run_tools_cmd does on a failure: `fail` calls `exit 1`
    snippet = f"""set -euo pipefail
fail() {{ echo "FAIL: $*" >&2; exit 1; }}
run_tools_linear() {{ fail "tools failed for $2"; }}
{function.group(0)}
if run_tools_linear_keep_going central 09185149 log; then echo ok; else echo failed; fi
echo still-running
"""
    result = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["failed", "still-running"]
    assert "FAIL: tools failed for 09185149" in result.stderr


def test_weekend_phase_5_runs_both_ags_through_the_keep_going_wrapper() -> None:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    phase_5 = script[script.index("if phase_enabled 5; then") :]
    assert 'run_tools_linear_keep_going central "$PRIMARY_AGS"' in phase_5
    assert 'run_tools_linear_keep_going central "$EXTRA_AGS"' in phase_5
    assert "run_tools_linear central" not in phase_5


def test_weekend_phase_5_runs_the_whole_state_by_default() -> None:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    state_line = next(line for line in script.splitlines() if line.startswith("STATE_PREFIX="))
    for env, expected in (({}, "09"), ({"WEEKEND_STATE": ""}, ""), ({"WEEKEND_STATE": "05"}, "05")):
        out = subprocess.run(
            ["bash", "-c", f'{state_line}; printf "%s" "$STATE_PREFIX"'],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert out.stdout == expected
    phase_5 = script[script.index("if phase_enabled 5; then") :]
    assert '--scope "${STATE_PREFIX}%"' in phase_5
    assert '-p linear -s "$STATE_PREFIX"' in phase_5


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
