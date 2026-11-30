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
    already succeeded, is currently active, or has already failed ``--max-failed-attempts``
    times (default: 2, allowing one automatic retry on a later night for transient flakes).
    ``manual``, ``skipped``, and ``canceled`` jobs do not suppress a nightly run.
  - Re-verifies the branch's live HEAD SHA immediately before triggering to avoid racing
    against a concurrent push.
  - Triggers up to ``--max-runs`` new pipelines (default: 4) with ``RUN_README_DEMO_E2E=1``.

Authentication (least privilege preferred):
  - Read API calls: ``CI_README_READ_TOKEN`` (scope: ``read_api``) or fallback ``CI_README_DISPATCH_TOKEN``.
  - Pipeline trigger: ``CI_README_TRIGGER_TOKEN`` (GitLab Pipeline Trigger Token via
    ``POST /trigger/pipeline`` — preferred because it triggers protected ``develop``/``main``
    with its creator's permissions without exposing a broad Maintainer ``api`` token),
    or fallback ``CI_README_DISPATCH_TOKEN`` via ``POST /pipeline`` (requires Maintainer
    role for protected refs).
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Protocol, Sequence

ACTIVE_OR_PASSED_STATUSES = frozenset(
    {
        "success",
        "running",
        "pending",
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
    action: (
        str  # triggered | dry_run | skipped_already_ran | skipped_no_ci_job | skipped_sha_moved | skipped_cap | error
    )
    detail: str


class GitLabClient(Protocol):
    def get_branch_sha(self, branch: str) -> str | None: ...
    def list_open_mrs(self) -> list[dict[str, Any]]: ...
    def get_file_raw(self, file_path: str, ref: str) -> str | None: ...
    def list_pipelines_for_sha(self, sha: str) -> list[dict[str, Any]]: ...
    def list_pipeline_jobs(self, pipeline_id: int) -> list[dict[str, Any]]: ...
    def trigger_pipeline(self, ref: str, variables: dict[str, str]) -> dict[str, Any]: ...


class UrllibGitLabClient:
    """Minimal stdlib-only GitLab REST API v4 client (never prints tokens)."""

    def __init__(
        self,
        api_v4_url: str,
        project_id: str,
        read_token: str,
        *,
        trigger_token: str = "",
        dispatch_token: str = "",
        timeout: int = 30,
        max_retries: int = 2,
    ) -> None:
        base = api_v4_url.rstrip("/")
        if not base.startswith("https://"):
            raise ValueError(f"GitLab API URL must use https:// (got {api_v4_url!r})")
        self._base = base
        self._project = urllib.parse.quote(str(project_id), safe="")
        self._read_token = read_token
        self._trigger_token = trigger_token
        self._dispatch_token = dispatch_token
        self._timeout = timeout
        self._max_retries = max_retries

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        form_data: dict[str, str] | None = None,
        raw: bool = False,
        token: str | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        url = f"{self._base}/projects/{self._project}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers: dict[str, str] = {"User-Agent": "infdb-nightly-readme-dispatch/1.1"}
        if token:
            headers["PRIVATE-TOKEN"] = token
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif form_data is not None:
            data = urllib.parse.urlencode(form_data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if not raw:
            headers["Accept"] = "application/json"

        # Retry transient 429/5xx/network errors on idempotent GETs only (never auto-retry POST).
        attempts = (self._max_retries + 1) if method == "GET" else 1
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:  # nosec B310
                    body = resp.read().decode("utf-8", errors="replace")
                    if raw:
                        return resp.status, body, dict(resp.headers)
                    try:
                        parsed = json.loads(body)
                    except json.JSONDecodeError as exc:
                        raise RuntimeError(f"Non-JSON response from {method} {path}: {body[:200]!r}") from exc
                    return resp.status, parsed, dict(resp.headers)
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", errors="replace")[:300]
                if method == "GET" and err.code in (429, 500, 502, 503, 504) and attempt < attempts:
                    time.sleep(min(2**attempt, 10))
                    continue
                return err.code, body, dict(err.headers)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if method == "GET" and attempt < attempts:
                    time.sleep(min(2**attempt, 10))
                    continue
                raise RuntimeError(f"Network error during {method} {path}: {exc}") from exc
        raise RuntimeError(f"Request failed for {method} {path}: {last_exc}")

    def _get_paginated(
        self,
        path: str,
        params: dict[str, str] | None = None,
        max_pages: int = 20,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            p = dict(params or {})
            p["per_page"] = "100"
            p["page"] = str(page)
            code, data, headers = self._request("GET", path, params=p, token=self._read_token)
            if code != 200 or not isinstance(data, list):
                raise RuntimeError(f"GitLab API GET {path} failed (HTTP {code}): {data}")
            results.extend(data)
            next_page = headers.get("x-next-page") or headers.get("X-Next-Page") or ""
            if not next_page:
                return results
        raise RuntimeError(f"GitLab API GET {path} exceeded max_pages={max_pages}; refusing silent truncation")

    def get_branch_sha(self, branch: str) -> str | None:
        encoded = urllib.parse.quote(branch, safe="")
        code, data, _ = self._request("GET", f"/repository/branches/{encoded}", token=self._read_token)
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
        code, data, _ = self._request(
            "GET",
            f"/repository/files/{encoded}/raw",
            params={"ref": ref},
            raw=True,
            token=self._read_token,
        )
        if code == 404:
            return None
        if code != 200:
            raise RuntimeError(f"GitLab API GET raw '{file_path}'@{ref[:8]} failed (HTTP {code}): {data}")
        return str(data)

    def list_pipelines_for_sha(self, sha: str) -> list[dict[str, Any]]:
        return self._get_paginated("/pipelines", {"sha": sha}, max_pages=5)

    def list_pipeline_jobs(self, pipeline_id: int) -> list[dict[str, Any]]:
        return self._get_paginated(f"/pipelines/{pipeline_id}/jobs", max_pages=5)

    def trigger_pipeline(self, ref: str, variables: dict[str, str]) -> dict[str, Any]:
        if self._trigger_token:
            form: dict[str, str] = {"token": self._trigger_token, "ref": ref}
            for k, v in variables.items():
                form[f"variables[{k}]"] = v
            code, data, _ = self._request("POST", "/trigger/pipeline", form_data=form)
            if code not in (200, 201) or not isinstance(data, dict):
                raise RuntimeError(f"GitLab API POST /trigger/pipeline for '{ref}' failed (HTTP {code}): {data}")
            return data

        if not self._dispatch_token:
            raise RuntimeError("Neither CI_README_TRIGGER_TOKEN nor CI_README_DISPATCH_TOKEN is configured")
        payload = {
            "ref": ref,
            "variables": [{"key": k, "value": v} for k, v in variables.items()],
        }
        code, data, _ = self._request("POST", "/pipeline", payload=payload, token=self._dispatch_token)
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

    non_drafts: list[dict[str, Any]] = []
    active_drafts: list[dict[str, Any]] = []
    for mr in mrs:
        if not mr.get("source_branch") or not mr.get("sha"):
            continue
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


def find_existing_job_status(
    client: GitLabClient,
    sha: str,
    job_name: str,
    *,
    max_failed_attempts: int = 2,
) -> tuple[int, str] | None:
    """Return ``(pipeline_id, reason)`` if ``job_name`` should not be re-triggered on ``sha``.

    Suppresses re-triggering if the job already passed or is active, or has already failed
    at least ``max_failed_attempts`` times (default 2: allows one automatic nightly retry
    against transient upstream download flakes). ``manual``, ``skipped``, ``canceled``, and
    orphaned ``created`` jobs do not block a nightly run.
    """
    pipelines = client.list_pipelines_for_sha(sha)
    failed_runs: list[int] = []
    for pipeline in pipelines:
        pid = int(pipeline["id"])
        jobs = client.list_pipeline_jobs(pid)
        for job in jobs:
            if job.get("name") != job_name:
                continue
            status = str(job.get("status"))
            if status in ACTIVE_OR_PASSED_STATUSES:
                return pid, status
            if status == "failed":
                failed_runs.append(pid)
    if len(failed_runs) >= max_failed_attempts:
        return failed_runs[0], f"failed ({len(failed_runs)}x)"
    return None


def dispatch_nightly(
    client: GitLabClient,
    *,
    job_name: str = "readme-demo-e2e",
    trigger_var: str = "RUN_README_DEMO_E2E",
    max_runs: int = 4,
    active_draft_days: int = 7,
    max_failed_attempts: int = 2,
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

            existing = find_existing_job_status(
                client,
                cand.sha,
                job_name,
                max_failed_attempts=max_failed_attempts,
            )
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

            # Re-check branch HEAD immediately before triggering to avoid racing a concurrent push.
            live_sha = client.get_branch_sha(cand.ref)
            if live_sha != cand.sha:
                outcomes.append(
                    DispatchOutcome(
                        ref=cand.ref,
                        sha=cand.sha,
                        action="skipped_sha_moved",
                        detail=f"{cand.reason}: branch HEAD moved to {(live_sha or 'deleted')[:8]}",
                    )
                )
                continue

            created = client.trigger_pipeline(cand.ref, {trigger_var: "1"})
            triggered_count += 1
            created_sha = str(created.get("sha") or "")[:8]
            web_url = created.get("web_url", "")
            outcomes.append(
                DispatchOutcome(
                    ref=cand.ref,
                    sha=cand.sha,
                    action="triggered",
                    detail=f"{cand.reason}: pipeline #{created.get('id')} sha={created_sha} ({web_url})",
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
    parser.add_argument("--max-runs", type=int, default=int(os.environ.get("NIGHTLY_MAX_RUNS", "4")))
    parser.add_argument(
        "--active-draft-days",
        type=int,
        default=int(os.environ.get("NIGHTLY_ACTIVE_DRAFT_DAYS", "7")),
    )
    parser.add_argument(
        "--max-failed-attempts",
        type=int,
        default=int(os.environ.get("NIGHTLY_MAX_FAILED_ATTEMPTS", "2")),
    )
    parser.add_argument("--dry-run", action="store_true", default=os.environ.get("NIGHTLY_DRY_RUN") == "1")
    args = parser.parse_args(argv)

    dispatch_token = os.environ.get("CI_README_DISPATCH_TOKEN", "").strip()
    read_token = os.environ.get("CI_README_READ_TOKEN", "").strip() or dispatch_token
    trigger_token = os.environ.get("CI_README_TRIGGER_TOKEN", "").strip()

    if not read_token:
        print(
            "ERROR: Set CI_README_READ_TOKEN (scope: read_api) + CI_README_TRIGGER_TOKEN (Pipeline Trigger Token), "
            "or CI_README_DISPATCH_TOKEN (Maintainer scope: api).",
            file=sys.stderr,
        )
        return 2
    if not args.dry_run and not (trigger_token or dispatch_token):
        print(
            "ERROR: Set CI_README_TRIGGER_TOKEN (recommended, Pipeline Trigger Token) "
            "or CI_README_DISPATCH_TOKEN to trigger pipelines.",
            file=sys.stderr,
        )
        return 2

    client = UrllibGitLabClient(
        args.api_url,
        args.project_id,
        read_token,
        trigger_token=trigger_token,
        dispatch_token=dispatch_token,
    )
    try:
        outcomes = dispatch_nightly(
            client,
            job_name=args.job_name,
            max_runs=args.max_runs,
            active_draft_days=args.active_draft_days,
            max_failed_attempts=args.max_failed_attempts,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: Nightly dispatch aborted while discovering candidates: {exc}", file=sys.stderr)
        return 1

    print(
        f"=== Nightly README Demo Dispatch (job={args.job_name}, max_runs={args.max_runs}, "
        f"active_draft_days={args.active_draft_days}, max_failed_attempts={args.max_failed_attempts}, "
        f"dry_run={args.dry_run}) ==="
    )
    for item in outcomes:
        print(f"  [{item.action:19s}] {item.ref} ({item.sha[:8]}) - {item.detail}")

    errors = [o for o in outcomes if o.action == "error"]
    triggered = [o for o in outcomes if o.action in ("triggered", "dry_run")]
    print(f"Summary: total={len(outcomes)}, triggered={len(triggered)}, errors={len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
