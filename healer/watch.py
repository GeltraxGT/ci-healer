"""Watch a repository's GitHub Actions runs and fetch failed job logs.

Implements the ``watch`` stage of the pipeline (see SCHEMA.md). All network
access goes through :mod:`healer.github_api`, so either ``GITHUB_TOKEN`` or
an authenticated ``gh`` CLI works.
"""

from __future__ import annotations

import re
from pathlib import Path

from healer import github_api


def _validate_repo(repo: str) -> str:
    """Return ``repo`` unchanged if it looks like ``OWNER/REPO``."""
    parts = repo.split("/")
    if len(parts) != 2 or not all(parts):
        raise ValueError(f"repo must be in OWNER/REPO form, got {repo!r}")
    return repo


def _normalise_run(raw: dict) -> dict:
    """Map a raw GitHub workflow-run object to the SCHEMA ``Run`` shape."""
    return {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "branch": raw.get("head_branch"),
        "sha": raw.get("head_sha"),
        "url": raw.get("html_url"),
        "created_at": raw.get("created_at"),
        "conclusion": raw.get("conclusion"),
        "event": raw.get("event"),
    }


def list_failed_runs(repo: str, limit: int = 10) -> list[dict]:
    """List the most recent failed workflow runs for ``repo`` (OWNER/REPO).

    Returns up to ``limit`` dicts with keys ``id``, ``name``, ``branch``,
    ``sha``, ``url``, ``created_at``, ``conclusion`` and ``event``.
    """
    _validate_repo(repo)
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    payload = github_api.api_get(
        f"repos/{repo}/actions/runs?status=failure&per_page={limit}"
    )
    runs = payload.get("workflow_runs", []) if isinstance(payload, dict) else []
    return [_normalise_run(run) for run in runs[:limit]]


def get_run(repo: str, run_id: int) -> dict:
    """Fetch one workflow run by id, in the same shape as list_failed_runs."""
    _validate_repo(repo)
    payload = github_api.api_get(f"repos/{repo}/actions/runs/{run_id}")
    return _normalise_run(payload if isinstance(payload, dict) else {})


def _repo_slug(repo: str) -> str:
    """Filesystem-safe slug for a repo, e.g. ``GeltraxGT/ci-healer`` ->
    ``GeltraxGT-ci-healer``."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", repo)


def _job_filename(job_name: str) -> str:
    """Filesystem-safe cache filename for a job name."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", job_name).strip("-.")
    return f"{safe or 'job'}.log"


def fetch_job_logs(repo: str, run_id: int, cache_dir) -> dict[str, str]:
    """Fetch the logs of every job in a run, keyed by job name.

    Logs are cached under ``{cache_dir}/{repo-slug}/{run_id}/{job}.log`` and
    a cached log is never refetched (the job *list* is still requested each
    call, so newly finished jobs are picked up). Jobs that were skipped have
    no logs and are omitted, as are jobs whose log endpoint returns 404
    (for example logs that have expired). If two jobs share a name, later
    ones are keyed ``"name (job-id)"`` so nothing is silently overwritten.
    """
    _validate_repo(repo)
    run_cache = Path(cache_dir) / _repo_slug(repo) / str(run_id)

    payload = github_api.api_get(
        f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"
    )
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []

    logs: dict[str, str] = {}
    for job in jobs:
        if job.get("conclusion") == "skipped":
            continue
        name = job.get("name") or f"job-{job.get('id')}"
        key = name
        if key in logs:
            key = f"{name} ({job.get('id')})"

        cache_file = run_cache / _job_filename(key)
        if cache_file.is_file():
            logs[key] = cache_file.read_text(encoding="utf-8", errors="replace")
            continue

        try:
            text = github_api.api_get_text(
                f"repos/{repo}/actions/jobs/{job.get('id')}/logs"
            )
        except github_api.HealerAPIError as exc:
            if exc.status == 404:
                continue
            raise

        run_cache.mkdir(parents=True, exist_ok=True)
        # Write via a temp file so an interrupted run never leaves a
        # truncated log in the cache to be trusted later.
        tmp_file = cache_file.with_suffix(".log.tmp")
        tmp_file.write_text(text, encoding="utf-8")
        tmp_file.replace(cache_file)
        logs[key] = text

    return logs
