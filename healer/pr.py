"""PR formatting and creation for CI Healer (Slice C).

Pure stdlib. The only external tools invoked are ``git`` and ``gh``, and
every subprocess call goes through the single :func:`_run` helper so tests
can mock it and no test ever touches the network.

Contracts (see SCHEMA.md)::

    Diagnosis = {failure_class, confidence, evidence, summary, proposed_fix}
    FixPlan   = {summary, files: [{path, new_content}], diff_lines}
    Refusal   = {reason, failure_class}

Dicts are the canonical shape; plain objects with matching attributes are
also accepted so the wiring slice is not forced into one representation.

Safety: this module never merges anything, and :func:`open_fix_pr` refuses
(defence in depth, on top of fixes.py's own rails) to write or commit any
fix that touches a secret-ish path.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath

# --------------------------------------------------------------------------
# Small accessors: accept dicts or attribute objects interchangeably.
# --------------------------------------------------------------------------


def _get(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _evidence_lines(diagnosis):
    evidence = _get(diagnosis, "evidence") or []
    if isinstance(evidence, str):
        return [evidence]
    return [str(line) for line in evidence]


def _is_llm_sourced(diagnosis) -> bool:
    """True when the diagnosis says it came from the optional LLM hook."""
    for flag in ("llm_sourced", "is_llm", "from_llm"):
        if _get(diagnosis, flag):
            return True
    for key in ("source", "origin", "engine", "diagnosis_source"):
        value = _get(diagnosis, key)
        if value and "llm" in str(value).lower():
            return True
    return False


def _source_statement(diagnosis) -> str:
    if _is_llm_sourced(diagnosis):
        return (
            "This diagnosis is **LLM-sourced** (produced by the optional "
            "bring-your-own-key LLM hook), not by the rule-based engine. "
            "Treat it as a suggestion and check the evidence below."
        )
    return (
        "This diagnosis is **rule-based**: it was produced by CI Healer's "
        "deterministic rule engine from the log evidence below, not by a "
        "language model."
    )


def _confidence_text(diagnosis) -> str:
    confidence = _get(diagnosis, "confidence")
    if confidence is None:
        return "not stated"
    try:
        value = float(confidence)
    except (TypeError, ValueError):
        return str(confidence)
    return f"{value:.0%} ({value:.2f})"


def _fenced(lines) -> str:
    """Fence evidence lines, lengthening the fence if they contain one."""
    text = "\n".join(lines) if lines else "(no log evidence captured)"
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _diagnosis_section(diagnosis) -> str:
    failure_class = _get(diagnosis, "failure_class") or "unknown"
    summary = _get(diagnosis, "summary") or "(no summary provided)"
    return "\n".join(
        [
            "## Diagnosis",
            "",
            f"- **Failure class:** `{failure_class}`",
            f"- **Confidence:** {_confidence_text(diagnosis)}",
            f"- **Summary:** {summary}",
            "",
            "### Log evidence",
            "",
            _fenced(_evidence_lines(diagnosis)),
        ]
    )


_HUMAN_REVIEW = (
    "**Human review is required.** CI Healer never auto-merges: this PR "
    "stays open until a human reviews the change and merges it (or closes "
    "it) themselves."
)


# --------------------------------------------------------------------------
# PR body / refusal report formatting (pure functions, no I/O)
# --------------------------------------------------------------------------


def format_pr_body(diagnosis, fix_plan, run_url) -> str:
    """Markdown body for a fix PR: diagnosis, evidence, change, verify."""
    files = _get(fix_plan, "files") or []
    fix_summary = _get(fix_plan, "summary") or "(no fix summary provided)"
    proposed = _get(diagnosis, "proposed_fix")

    changed = []
    for entry in files:
        path = _get(entry, "path") or "(unknown path)"
        changed.append(f"- `{path}`")
    if not changed:
        changed.append("- (no files listed in the fix plan)")

    diff_lines = _get(fix_plan, "diff_lines")
    diff_note = (
        f" The plan reports {diff_lines} changed line(s), within the "
        "allowlisted fix size cap."
        if diff_lines is not None
        else ""
    )

    parts = [
        "## CI Healer fix",
        "",
        _source_statement(diagnosis),
        "",
        _diagnosis_section(diagnosis),
        "",
        "## What changed and why",
        "",
        fix_summary,
        "",
    ]
    if proposed:
        parts += [f"Proposed fix from the diagnosis: {proposed}", ""]
    parts += [
        "Files changed:",
        "",
        *changed,
        "",
        "Only the allowlisted change for this failure class was applied."
        + diff_note,
        "",
        "## How to verify",
        "",
        "1. Wait for CI on this branch to run and confirm it goes green — "
        "that is the same workflow that failed, now with the fix applied.",
        "2. Alternatively, re-run the failed workflow from the run linked "
        "below and compare its outcome.",
        "3. Review the diff itself: it should contain only the change "
        "described above.",
        "",
        "## Failed run",
        "",
        f"- {run_url}" if run_url else "- (run URL not provided)",
        "",
        "---",
        "",
        _HUMAN_REVIEW,
        "",
    ]
    return "\n".join(parts)


def format_refusal_report(diagnosis, refusal, run_url) -> str:
    """Markdown report for a failure CI Healer refused to auto-fix."""
    reason = _get(refusal, "reason") or "(no reason provided)"
    failure_class = (
        _get(refusal, "failure_class")
        or _get(diagnosis, "failure_class")
        or "unknown"
    )

    parts = [
        "## CI Healer: no automatic fix",
        "",
        _source_statement(diagnosis),
        "",
        "CI Healer diagnosed this failure but **refused to open a fix PR**. "
        "No files were changed and no branch was pushed.",
        "",
        _diagnosis_section(diagnosis),
        "",
        "## Why it refused",
        "",
        f"- **Failure class:** `{failure_class}`",
        f"- **Reason:** {reason}",
        "",
        "Failures outside the per-class allowlist (including "
        "`permission-scope`, `network-flake`, and `unknown`) are reported, "
        "never guessed at. Fixes touching secrets, credentials, or "
        "permission scopes are always refused.",
        "",
        "## What a human should do",
        "",
        "1. Open the failed run linked below and read the log evidence "
        "above in context.",
        "2. Decide on the fix manually — this class of failure needs a "
        "judgement call the agent is not allowed to make.",
        "3. Push the fix yourself (or re-run the workflow if the failure "
        "looks transient) and confirm CI goes green.",
        "",
        "## Failed run",
        "",
        f"- {run_url}" if run_url else "- (run URL not provided)",
        "",
        "---",
        "",
        _HUMAN_REVIEW.replace(
            "this PR stays open until a human reviews the change and merges "
            "it (or closes it) themselves",
            "any fix for this failure must be written, reviewed, and merged "
            "by a human",
        ),
        "",
    ]
    return "\n".join(parts)


# --------------------------------------------------------------------------
# Branch naming
# --------------------------------------------------------------------------

_RUN_ID_RE = re.compile(r"/actions/runs/(\d+)")


def extract_run_id(run_url):
    """Pull the numeric run id out of a GitHub Actions run URL, or None."""
    if run_url is None:
        return None
    if isinstance(run_url, int):
        return run_url
    match = _RUN_ID_RE.search(str(run_url))
    return int(match.group(1)) if match else None


def branch_name(run_url, failure_class) -> str:
    """``ci-healer/fix-{run_id}-{class}`` for a run URL (or bare run id)."""
    run_id = extract_run_id(run_url)
    if run_id is None:
        raise ValueError(
            f"cannot derive a run id from run_url={run_url!r}; expected a "
            "GitHub Actions run URL containing /actions/runs/<id>"
        )
    slug = re.sub(r"[^a-z0-9]+", "-", str(failure_class or "unknown").lower())
    slug = slug.strip("-") or "unknown"
    return f"ci-healer/fix-{run_id}-{slug}"


# --------------------------------------------------------------------------
# Secret-path guard (defence in depth; fixes.py enforces this too)
# --------------------------------------------------------------------------

_SECRET_BASENAME_PATTERNS = (
    re.compile(r"^\.env($|\.)"),          # .env, .env.local, ...
    re.compile(r"secret", re.I),
    re.compile(r"credential", re.I),
    re.compile(r"passwd|password", re.I),
    re.compile(r"\.pem$", re.I),
    re.compile(r"\.key$", re.I),
    re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)($|\.)"),
    re.compile(r"^\.netrc$"),
    re.compile(r"^\.npmrc$"),
    re.compile(r"^\.pypirc$"),
)
_SECRET_DIR_NAMES = {".ssh", ".aws", ".gnupg"}


def is_secret_path(path) -> bool:
    """True if a repo-relative path looks like it holds secrets."""
    pure = PurePosixPath(str(path).replace("\\", "/"))
    if any(part in _SECRET_DIR_NAMES for part in pure.parts):
        return True
    name = pure.name
    return any(pattern.search(name) for pattern in _SECRET_BASENAME_PATTERNS)


class SecretPathRefusal(ValueError):
    """Raised when a fix plan touches a secret-ish path. Nothing is run."""


def _validate_fix_files(fix_plan):
    """Return [(path, new_content), ...] or raise before anything runs."""
    files = _get(fix_plan, "files") or []
    validated = []
    for entry in files:
        path = _get(entry, "path")
        content = _get(entry, "new_content")
        if not path:
            raise ValueError("fix plan entry is missing a path")
        pure = PurePosixPath(str(path).replace("\\", "/"))
        if pure.is_absolute() or ".." in pure.parts:
            raise ValueError(f"fix plan path escapes the repo: {path!r}")
        if is_secret_path(pure):
            raise SecretPathRefusal(
                f"refusing to open a PR: fix touches secret-ish path "
                f"{path!r}; CI Healer never modifies secrets or credentials"
            )
        if content is None:
            raise ValueError(f"fix plan entry for {path!r} has no new_content")
        validated.append((str(pure), str(content)))
    if not validated:
        raise ValueError("fix plan contains no files; nothing to open a PR for")
    return validated


# --------------------------------------------------------------------------
# Opening the PR (git + gh). Never merges.
# --------------------------------------------------------------------------


def _run(cmd, cwd):
    """The single subprocess choke point. Tests mock this; nothing else
    in this module spawns a process. Returns stripped stdout."""
    result = subprocess.run(
        cmd,
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _pr_title(diagnosis, fix_plan) -> str:
    failure_class = _get(diagnosis, "failure_class") or "unknown"
    summary = (
        _get(fix_plan, "summary")
        or _get(diagnosis, "summary")
        or "fix failing CI"
    )
    summary = " ".join(str(summary).split())
    title = f"fix(ci): {summary} [{failure_class}]"
    return title if len(title) <= 120 else title[:117].rstrip() + "..."


def open_fix_pr(repo, fix_plan, diagnosis, run_url, workdir) -> str:
    """Write the fix into ``workdir``, branch, commit, push, open a PR.

    ``workdir`` must be a checkout of ``repo`` (``OWNER/REPO``) with an
    ``origin`` remote and ``gh`` authenticated. Returns the PR URL printed
    by ``gh pr create``. Never merges, never approves, never enables
    auto-merge.

    Raises before running any command if the plan touches a secret-ish
    path, escapes the repo, or is empty.
    """
    files = _validate_fix_files(fix_plan)
    branch = branch_name(run_url, _get(diagnosis, "failure_class"))
    workdir = Path(workdir)
    if not workdir.is_dir():
        raise ValueError(f"workdir does not exist: {workdir}")

    _run(["git", "checkout", "-b", branch], cwd=workdir)

    for path, content in files:
        target = workdir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    _run(["git", "add", "--", *[path for path, _ in files]], cwd=workdir)
    _run(
        [
            "git",
            "commit",
            "-m",
            _pr_title(diagnosis, fix_plan),
            "-m",
            f"Opened by CI Healer for failed run {run_url}. "
            "Rule-based diagnosis unless stated otherwise in the PR body; "
            "human review required, never auto-merged.",
        ],
        cwd=workdir,
    )
    _run(["git", "push", "-u", "origin", branch], cwd=workdir)

    output = _run(
        [
            "gh",
            "pr",
            "create",
            "--repo",
            str(repo),
            "--head",
            branch,
            "--title",
            _pr_title(diagnosis, fix_plan),
            "--body",
            format_pr_body(diagnosis, fix_plan, run_url),
        ],
        cwd=workdir,
    )
    # gh prints the PR URL; take the last URL-looking line defensively.
    urls = [line.strip() for line in output.splitlines() if "://" in line]
    return urls[-1] if urls else output
