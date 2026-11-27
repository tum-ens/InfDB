#!/usr/bin/env python3
"""Nightly GitLab CI dispatcher for per-commit README + Demo E2E runs.

Discovers target branches in priority order:
  1. ``develop`` (if present)
  2. ``main`` (if present)
  3. Open non-draft merge requests (most recently updated first)
  4. Open draft merge requests updated within ``--active-draft-days`` (default: 7)

For each unique commit SHA:
  - Verifies the commit's ``.gitlab-ci.yml`` defines the target job (Variant A guard)
    so older branches without the job are skipped instead of triggering full pipelines.
  - Checks existing pipelines/jobs for that exact commit SHA and skips if the job has
    already executed (``success``, ``failed``, ``running``, ``pending``, ``created``,
    ``preparing``, ``waiting_for_resource``). ``manual``, ``skipped``, and ``canceled``
    jobs do not suppress a nightly run.
  - Triggers up to ``--max-runs`` new pipelines with ``RUN_README_DEMO_E2E=1``.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Protocol, Sequence

DONE_OR_ACTIVE_JOB_STATUSES = frozenset(
    {
        "success",
        "failed",
        "running",
        "pending",
        "created",
        "preparing",
        "waiting_for_resource",
    }
)


@dataclasses.dataclass(frozen=True)
class Candidate:
    ref: str
    sha: str
    reason: str
    priority: int
    updated_at: str = ""


@dataclasses.dataclass(frozen=True)
class DispatchOutcome:
    ref: str
    sha: str
    action: str  # triggered | dry_run | skipped_already_ran | skipped_no_ci_job | skipped_cap | error
    detail: str


class GitLabClient(Protocol):
    def get_branch_sha(self, branch: str) -> str | None: ...
    def list_open_mrs(self) -> list[dict[str, Any]]: ...
    def get_file_raw(self, file_path: str, ref: str) -> str | None: ...
    def list_pipelines_for_sha(self, sha: str) -> list[dict[str, Any]]: ...
    def list_pipeline_jobs(self, pipeline_id: int) -> list[dict[str, Any]]: ...
    def trigger_pipeline(self, ref: str, variables: dict[str, str]) -> dict[str, Any]: ...


class UrllibGitLabClient:
    """Minimal stdlib-only GitLab REST API v4 client (never prints the token)."""

    def __init__(self, api_v4_url: str, project_id: str, token: str, timeout: int = 30) -> None:
        base = api_v4_url.rstrip("/")
        if not base.startswith(("https://", "http://")):
            raise ValueError(f"Unsupported GitLab API URL scheme: {api_v4_url!r}")
        self._base = base
        self._project = urllib.parse.quote(str(project_id), safe="")
        self._token = token
        self._timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        raw: bool = False,
    ) -> tuple[int, Any, dict[str, str]]:
        url = f"{self._base}/projects/{self._project}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {
            "PRIVATE-TOKEN": self._token,
            "User-Agent": "infdb-nightly-readme-dispatch/1.0",
        }
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if not raw:
            headers["Accept"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # nosec B310
                body = resp.read().decode("utf-8", errors="replace")
                parsed = body if raw else json.loads(body)
                return resp.status, parsed, dict(resp.headers)
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", errors="replace")[:300]
            return err.code, body, dict(err.headers)

    def _get_paginated(
        self, path: str, params: dict[str, str] | None = None, max_pages: int = 10
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            p = dict(params or {})
            p["per_page"] = "100"
            p["page"] = str(page)
            code, data, headers = self._request("GET", path, params=p)
            if code != 200 or not isinstance(data, list):
                raise RuntimeError(f"GitLab API GET {path} failed (HTTP {code}): {data}")
            results.extend(data)
            next_page = headers.get("x-next-page") or headers.get("X-Next-Page") or ""
            if not next_page:
                break
        return results

    def get_branch_sha(self, branch: str) -> str | None:
        encoded = urllib.parse.quote(branch, safe="")
        code, data, _ = self._request("GET", f"/repository/branches/{encoded}")
        if code == 404:
            return None
        if code != 200 or not isinstance(data, dict):
            raise RuntimeError(f"GitLab API GET branch '{branch}' failed (HTTP {code}): {data}")
        commit = data.get("commit") or {}
        return str(commit["id"]) if commit.get("id") else None

    def list_open_mrs(self) -> list[dict[str, Any]]:
        return self._get_paginated(
            "/merge_requests",
            {"state": "opened", "order_by": "updated_at", "sort": "desc"},
        )

    def get_file_raw(self, file_path: str, ref: str) -> str | None:
        encoded = urllib.parse.quote(file_path, safe="")
        code, data, _ = self._request("GET", f"/repository/files/{encoded}/raw", params={"ref": ref}, raw=True)
        if code == 404:
            return None
        if code != 200:
            raise RuntimeError(f"GitLab API GET raw '{file_path}'@{ref[:8]} failed (HTTP {code}): {data}")
        return str(data)

    def list_pipelines_for_sha(self, sha: str) -> list[dict[str, Any]]:
        return self._get_paginated("/pipelines", {"sha": sha}, max_pages=3)

    def list_pipeline_jobs(self, pipeline_id: int) -> list[dict[str, Any]]:
        return self._get_paginated(f"/pipelines/{pipeline_id}/jobs", max_pages=3)

    def trigger_pipeline(self, ref: str, variables: dict[str, str]) -> dict[str, Any]:
        payload = {
            "ref": ref,
            "variables": [{"key": k, "value": v} for k, v in variables.items()],
        }
        code, data, _ = self._request("POST", "/pipeline", payload=payload)
        if code not in (200, 201) or not isinstance(data, dict):
            raise RuntimeError(f"GitLab API POST /pipeline for '{ref}' failed (HTTP {code}): {data}")
        return data


def _parse_iso_utc(raw: str) -> dt.datetime | None:
    if not raw:
        return None
    normalized = raw.strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def ci_defines_job(gitlab_ci_yaml: str | None, job_name: str) -> bool:
    """Return True if ``.gitlab-ci.yml`` defines ``<job_name>:`` at top level."""
    if not gitlab_ci_yaml:
        return False
    pattern = re.compile(rf"^{re.escape(job_name)}\s*:", re.MULTILINE)
    return bool(pattern.search(gitlab_ci_yaml))


def collect_candidates(
    client: GitLabClient,
    *,
    now: dt.datetime,
    active_draft_days: int = 7,
    protected_refs: Sequence[str] = ("develop", "main"),
) -> list[Candidate]:
    """Collect deduplicated candidate commits in priority order."""
    candidates: list[Candidate] = []
    seen_shas: set[str] = set()

    for idx, branch in enumerate(protected_refs):
        sha = client.get_branch_sha(branch)
        if sha and sha not in seen_shas:
            seen_shas.add(sha)
            candidates.append(Candidate(ref=branch, sha=sha, reason=f"core branch ({branch})", priority=idx))

    cutoff = now.astimezone(dt.timezone.utc) - dt.timedelta(days=active_draft_days)
    mrs = client.list_open_mrs()

    # Non-draft MRs first, then recently active draft MRs (each group sorted newest updated_at first).
    non_drafts: list[dict[str, Any]] = []
    active_drafts: list[dict[str, Any]] = []
    for mr in mrs:
        if not mr.get("source_branch") or not mr.get("sha"):
            continue
        # Skip cross-fork MRs (source_project_id != target_project_id) whose branch does not exist here.
        if mr.get("source_project_id") and mr.get("target_project_id"):
            if mr["source_project_id"] != mr["target_project_id"]:
                continue
        if mr.get("draft"):
            upd = _parse_iso_utc(str(mr.get("updated_at") or ""))
            if upd is not None and upd >= cutoff:
                active_drafts.append(mr)
        else:
            non_drafts.append(mr)

    non_drafts.sort(key=lambda m: str(m.get("updated_at") or ""), reverse=True)
    active_drafts.sort(key=lambda m: str(m.get("updated_at") or ""), reverse=True)

    for priority, group, label in (
        (10, non_drafts, "open MR"),
        (20, active_drafts, f"active draft MR (<={active_draft_days}d)"),
    ):
        for mr in group:
            sha = str(mr["sha"])
            if sha in seen_shas:
                continue
            seen_shas.add(sha)
            iid = mr.get("iid", "?")
            candidates.append(
                Candidate(
                    ref=str(mr["source_branch"]),
                    sha=sha,
                    reason=f"!{iid} ({label})",
                    priority=priority,
                    updated_at=str(mr.get("updated_at") or ""),
                )
            )

    return candidates


def find_existing_job_status(client: GitLabClient, sha: str, job_name: str) -> tuple[int, str] | None:
    """Return ``(pipeline_id, status)`` if ``job_name`` already ran/is active on ``sha``."""
    pipelines = client.list_pipelines_for_sha(sha)
    for pipeline in pipelines:
        pid = int(pipeline["id"])
        jobs = client.list_pipeline_jobs(pid)
        for job in jobs:
            if job.get("name") == job_name and str(job.get("status")) in DONE_OR_ACTIVE_JOB_STATUSES:
                return pid, str(job["status"])
    return None


def dispatch_nightly(
    client: GitLabClient,
    *,
    job_name: str = "readme-demo-e2e",
    trigger_var: str = "RUN_README_DEMO_E2E",
    max_runs: int = 8,
    active_draft_days: int = 7,
    dry_run: bool = False,
    now: dt.datetime | None = None,
) -> list[DispatchOutcome]:
    """Inspect candidate commits and trigger ``job_name`` for untested SHAs."""
    current_time = now or dt.datetime.now(dt.timezone.utc)
    candidates = collect_candidates(client, now=current_time, active_draft_days=active_draft_days)
    outcomes: list[DispatchOutcome] = []
    triggered_count = 0

    for cand in candidates:
        try:
            ci_yaml = client.get_file_raw(".gitlab-ci.yml", cand.sha)
            if not ci_defines_job(ci_yaml, job_name):
                outcomes.append(
                    DispatchOutcome(
                        ref=cand.ref,
                        sha=cand.sha,
                        action="skipped_no_ci_job",
                        detail=f"{cand.reason}: .gitlab-ci.yml has no '{job_name}' job",
                    )
                )
                continue

            existing = find_existing_job_status(client, cand.sha, job_name)
            if existing is not None:
                pid, status = existing
                outcomes.append(
                    DispatchOutcome(
                        ref=cand.ref,
                        sha=cand.sha,
                        action="skipped_already_ran",
                        detail=f"{cand.reason}: {job_name}={status} in pipeline #{pid}",
                    )
                )
                continue

            if triggered_count >= max_runs:
                outcomes.append(
                    DispatchOutcome(
                        ref=cand.ref,
                        sha=cand.sha,
                        action="skipped_cap",
                        detail=f"{cand.reason}: reached max_runs={max_runs}",
                    )
                )
                continue

            if dry_run:
                triggered_count += 1
                outcomes.append(
                    DispatchOutcome(
                        ref=cand.ref,
                        sha=cand.sha,
                        action="dry_run",
                        detail=f"{cand.reason}: would trigger {trigger_var}=1",
                    )
                )
                continue

            created = client.trigger_pipeline(cand.ref, {trigger_var: "1"})
            triggered_count += 1
            outcomes.append(
                DispatchOutcome(
                    ref=cand.ref,
                    sha=cand.sha,
                    action="triggered",
                    detail=f"{cand.reason}: pipeline #{created.get('id')} ({created.get('web_url', '')})",
                )
            )
        except Exception as exc:  # noqa: BLE001
            outcomes.append(
                DispatchOutcome(
                    ref=cand.ref,
                    sha=cand.sha,
                    action="error",
                    detail=f"{cand.reason}: {exc}",
                )
            )

    return outcomes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nightly per-commit dispatcher for InfDB README + Demo E2E")
    parser.add_argument("--api-url", default=os.environ.get("CI_API_V4_URL", "https://git-ce.rwth-aachen.de/api/v4"))
    parser.add_argument("--project-id", default=os.environ.get("CI_PROJECT_ID", "need/NEED-infdb"))
    parser.add_argument("--job-name", default=os.environ.get("NIGHTLY_JOB_NAME", "readme-demo-e2e"))
    parser.add_argument("--max-runs", type=int, default=int(os.environ.get("NIGHTLY_MAX_RUNS", "8")))
    parser.add_argument(
        "--active-draft-days",
        type=int,
        default=int(os.environ.get("NIGHTLY_ACTIVE_DRAFT_DAYS", "7")),
    )
    parser.add_argument("--dry-run", action="store_true", default=os.environ.get("NIGHTLY_DRY_RUN") == "1")
    args = parser.parse_args(argv)

    token = os.environ.get("CI_README_DISPATCH_TOKEN", "").strip()
    if not token:
        print(
            "ERROR: CI_README_DISPATCH_TOKEN is not set. Create a Project Access Token (scope: api, role: Developer) "
            "and store it as a masked/protected CI/CD variable named CI_README_DISPATCH_TOKEN.",
            file=sys.stderr,
        )
        return 2

    client = UrllibGitLabClient(args.api_url, args.project_id, token)
    outcomes = dispatch_nightly(
        client,
        job_name=args.job_name,
        max_runs=args.max_runs,
        active_draft_days=args.active_draft_days,
        dry_run=args.dry_run,
    )

    print(
        f"=== Nightly README Demo Dispatch (job={args.job_name}, max_runs={args.max_runs}, "
        f"active_draft_days={args.active_draft_days}, dry_run={args.dry_run}) ==="
    )
    for item in outcomes:
        print(f"  [{item.action:19s}] {item.ref} ({item.sha[:8]}) - {item.detail}")

    errors = [o for o in outcomes if o.action == "error"]
    triggered = [o for o in outcomes if o.action in ("triggered", "dry_run")]
    print(f"Summary: total={len(outcomes)}, triggered={len(triggered)}, errors={len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
