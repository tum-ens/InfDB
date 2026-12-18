"""Unit tests for the nightly README Demo CI dispatcher and .gitlab-ci.yml contracts."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "ci"))

import nightly_readme_dispatch as disp  # noqa: E402


class FakeGitLabClient:
    """In-memory stub for ``nightly_readme_dispatch.GitLabClient``."""

    def __init__(
        self,
        *,
        branches: dict[str, str],
        mrs: list[dict[str, Any]],
        ci_files: dict[str, str | None],
        pipelines_by_sha: dict[str, list[dict[str, Any]]],
        jobs_by_pipeline: dict[int, list[dict[str, Any]]],
        live_branch_shas: dict[str, str | None] | None = None,
    ) -> None:
        self.branches = dict(branches)
        self.live_branch_shas = live_branch_shas
        self.mrs = mrs
        self.ci_files = ci_files
        self.pipelines_by_sha = pipelines_by_sha
        self.jobs_by_pipeline = jobs_by_pipeline
        self.triggered: list[tuple[str, dict[str, str]]] = []
        self._next_pid = 9000
        self._branch_calls: dict[str, int] = {}

    def get_branch_sha(self, branch: str) -> str | None:
        self._branch_calls[branch] = self._branch_calls.get(branch, 0) + 1
        # Simulate a concurrent push on the second lookup if live_branch_shas is provided.
        if self.live_branch_shas is not None and branch in self.live_branch_shas:
            if self._branch_calls[branch] > 1 or branch not in self.branches:
                return self.live_branch_shas[branch]
        return self.branches.get(branch)

    def list_open_mrs(self) -> list[dict[str, Any]]:
        return list(self.mrs)

    def get_file_raw(self, file_path: str, ref: str) -> str | None:
        assert file_path == ".gitlab-ci.yml"
        return self.ci_files.get(ref)

    def list_pipelines_for_sha(self, sha: str) -> list[dict[str, Any]]:
        return list(self.pipelines_by_sha.get(sha, []))

    def list_pipeline_jobs(self, pipeline_id: int) -> list[dict[str, Any]]:
        return list(self.jobs_by_pipeline.get(pipeline_id, []))

    def trigger_pipeline(self, ref: str, variables: dict[str, str]) -> dict[str, Any]:
        self.triggered.append((ref, variables))
        pid = self._next_pid
        self._next_pid += 1
        return {
            "id": pid,
            "sha": self.branches.get(ref, "deadbeef"),
            "web_url": f"https://example.invalid/pipelines/{pid}",
        }


HAS_DEMO_CI = "stages:\n  - test\n\nreadme-demo-e2e:\n  stage: test\n"
OLD_CI_WITHOUT_DEMO = "stages:\n  - test\n\ntest:\n  stage: test\n"
NOW = dt.datetime(2026, 11, 27, 1, 0, tzinfo=dt.timezone.utc)


def test_priority_dedup_draft_window_and_variant_a_guard() -> None:
    client = FakeGitLabClient(
        branches={
            "develop": "sha_dev",
            "main": "sha_main",
            "feat/new-mr": "sha_mr11",
            "feat/active-draft": "sha_draft_active",
        },
        mrs=[
            {
                "iid": 10,
                "source_branch": "mr-same-as-dev",
                "sha": "sha_dev",
                "draft": False,
                "updated_at": "2026-11-26T20:00:00Z",
            },
            {
                "iid": 11,
                "source_branch": "feat/new-mr",
                "sha": "sha_mr11",
                "draft": False,
                "updated_at": "2026-11-26T18:00:00Z",
            },
            {
                "iid": 12,
                "source_branch": "feat/active-draft",
                "sha": "sha_draft_active",
                "draft": True,
                "updated_at": "2026-11-24T12:00:00Z",
            },
            {
                "iid": 13,
                "source_branch": "feat/stale-draft",
                "sha": "sha_draft_stale",
                "draft": True,
                "updated_at": "2026-11-07T00:00:00Z",
            },
            {
                "iid": 14,
                "source_branch": "feat/old-ci",
                "sha": "sha_old_ci",
                "draft": False,
                "updated_at": "2026-11-26T22:00:00Z",
            },
            {
                "iid": 15,
                "source_branch": "fork-branch",
                "sha": "sha_fork",
                "draft": False,
                "source_project_id": 999,
                "target_project_id": 29020,
                "updated_at": "2026-11-26T23:00:00Z",
            },
        ],
        ci_files={
            "sha_dev": HAS_DEMO_CI,
            "sha_main": HAS_DEMO_CI,
            "sha_mr11": HAS_DEMO_CI,
            "sha_draft_active": HAS_DEMO_CI,
            "sha_old_ci": OLD_CI_WITHOUT_DEMO,
        },
        pipelines_by_sha={
            "sha_dev": [{"id": 100}],
            "sha_main": [{"id": 101}],
        },
        jobs_by_pipeline={
            100: [{"name": "readme-demo-e2e", "status": "success"}],
            101: [{"name": "readme-demo-e2e", "status": "manual"}],
        },
    )

    outcomes = disp.dispatch_nightly(client, max_runs=4, active_draft_days=7, now=NOW)
    by_ref = {o.ref: o.action for o in outcomes}

    assert by_ref["develop"] == "skipped_already_ran"
    assert by_ref["main"] == "triggered"
    assert by_ref["feat/new-mr"] == "triggered"
    assert by_ref["feat/active-draft"] == "triggered"
    assert by_ref["feat/old-ci"] == "skipped_no_ci_job"
    assert "feat/stale-draft" not in by_ref
    assert "fork-branch" not in by_ref
    assert "mr-same-as-dev" not in by_ref

    assert [ref for ref, _ in client.triggered] == ["main", "feat/new-mr", "feat/active-draft"]
    assert all(vars_ == {"RUN_README_DEMO_E2E": "1"} for _, vars_ in client.triggered)


def test_failed_retries_once_and_sha_race_is_skipped() -> None:
    client = FakeGitLabClient(
        branches={
            "develop": "sha_failed_twice",
            "b-failed-once": "sha_failed_once",
            "b-running": "sha_running",
            "b-canceled": "sha_canceled",
            "b-raced": "sha_newer_push",
        },
        mrs=[
            {
                "iid": 1,
                "source_branch": "b-failed-once",
                "sha": "sha_failed_once",
                "draft": False,
                "updated_at": "2026-11-26T12:00:00Z",
            },
            {
                "iid": 2,
                "source_branch": "b-running",
                "sha": "sha_running",
                "draft": False,
                "updated_at": "2026-11-26T11:00:00Z",
            },
            {
                "iid": 3,
                "source_branch": "b-canceled",
                "sha": "sha_canceled",
                "draft": False,
                "updated_at": "2026-11-26T10:00:00Z",
            },
            {
                "iid": 4,
                "source_branch": "b-raced",
                "sha": "sha_raced",
                "draft": False,
                "updated_at": "2026-11-26T09:00:00Z",
            },
        ],
        ci_files={
            "sha_failed_twice": HAS_DEMO_CI,
            "sha_failed_once": HAS_DEMO_CI,
            "sha_running": HAS_DEMO_CI,
            "sha_canceled": HAS_DEMO_CI,
            "sha_raced": HAS_DEMO_CI,
        },
        pipelines_by_sha={
            "sha_failed_twice": [{"id": 1}, {"id": 2}],
            "sha_failed_once": [{"id": 3}],
            "sha_running": [{"id": 4}],
            "sha_canceled": [{"id": 5}],
        },
        jobs_by_pipeline={
            1: [{"name": "readme-demo-e2e", "status": "failed"}],
            2: [{"name": "readme-demo-e2e", "status": "failed"}],
            3: [{"name": "readme-demo-e2e", "status": "failed"}],
            4: [{"name": "readme-demo-e2e", "status": "running"}],
            5: [{"name": "readme-demo-e2e", "status": "canceled"}],
        },
    )
    outcomes = disp.dispatch_nightly(client, max_failed_attempts=2, max_runs=4, now=NOW)
    by_ref = {o.ref: o.action for o in outcomes}
    assert by_ref == {
        "develop": "skipped_already_ran",
        "b-failed-once": "triggered",
        "b-running": "skipped_already_ran",
        "b-canceled": "triggered",
        "b-raced": "skipped_sha_moved",
    }


def test_max_runs_cap_dry_run_and_https_scheme_check() -> None:
    client = FakeGitLabClient(
        branches={"develop": "sha_1", "main": "sha_2"},
        mrs=[
            {
                "iid": 3,
                "source_branch": "b3",
                "sha": "sha_3",
                "draft": False,
                "updated_at": "2026-11-26T10:00:00Z",
            }
        ],
        ci_files={"sha_1": HAS_DEMO_CI, "sha_2": HAS_DEMO_CI, "sha_3": HAS_DEMO_CI},
        pipelines_by_sha={},
        jobs_by_pipeline={},
    )
    outcomes = disp.dispatch_nightly(client, max_runs=2, dry_run=True, now=NOW)
    assert [o.action for o in outcomes] == ["dry_run", "dry_run", "skipped_cap"]
    assert client.triggered == []

    with pytest.raises(ValueError, match="https://"):
        disp.UrllibGitLabClient("http://insecure.example/api/v4", "need/NEED-infdb", "tok")


def test_gitlab_ci_and_default_import_template_contracts() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    assert ci["workflow"]["auto_cancel"]["on_new_commit"] == "interruptible"
    assert ci["default"]["interruptible"] is True
    assert ci["readme-install-e2e"]["resource_group"] == "infdb-docker-e2e"
    assert ci["readme-demo-e2e"]["resource_group"] == "infdb-docker-e2e"
    assert ci["readme-demo-e2e"]["interruptible"] is False
    assert ci["nightly-readme-demo-dispatch"]["resource_group"] == "nightly-readme-demo-dispatch"
    assert ci["nightly-readme-demo-dispatch"]["interruptible"] is False
    for fast_job in ("pre-commit-hook", "lint", "type-check", "security", "docs-build"):
        assert ci[fast_job]["needs"] == ["setup"], f"{fast_job} should run immediately after setup"

    # Pages deploy must wait for all blocking quality gates + test + readme-install-e2e and stay on the default branch.
    assert ci["pages"]["needs"] == [
        "import-lock",
        "test",
        "readme-install-e2e",
        "pre-commit-hook",
        "lint",
        "type-check",
        "security",
        "gitleaks",
    ]
    pages_rules = ci["pages"]["rules"]
    assert any("$CI_DEFAULT_BRANCH" in str(rule.get("if", "")) for rule in pages_rules)

    # readme-install-e2e must use recursive dir/**/* patterns compared against develop.
    install_rules = ci["readme-install-e2e"]["rules"]
    change_rules = [rule for rule in install_rules if "changes" in rule]
    assert len(change_rules) == 1
    assert change_rules[0]["when"] == "on_success"
    changes_cfg = change_rules[0]["changes"]
    assert changes_cfg["compare_to"] == "refs/heads/develop"
    assert "services/**/*" in changes_cfg["paths"]
    assert "tools/**/*" in changes_cfg["paths"]

    # gitleaks must run on full history (no shallow-root diffs on long-lived branch merges)
    # and emit redacted verbose findings so failures show rule/file/commit.
    gitleaks_job = ci["gitleaks"]
    assert str(gitleaks_job.get("variables", {}).get("GIT_DEPTH")) == "0"
    gitleaks_script = "\n".join(gitleaks_job["script"])
    assert "--redact=100" in gitleaks_script
    assert "--verbose" in gitleaks_script
    assert "git cat-file -e" in gitleaks_script
    assert "CI_MERGE_REQUEST_DIFF_BASE_SHA" in gitleaks_script

    # Default import template must not enable internal NEED-cloud DWD source by default.
    tpl = yaml.safe_load((REPO_ROOT / "configs" / "config-infdb-import.yml.template").read_text(encoding="utf-8"))
    assert tpl["infdb-import"]["sources"]["dwd"]["status"] == "not-active"
