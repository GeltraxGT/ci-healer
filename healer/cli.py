"""CI Healer CLI (Slice B wiring A+B+C).

    python3 -m healer watch    --repo OWNER/REPO
    python3 -m healer diagnose --repo OWNER/REPO --run ID
    python3 -m healer diagnose --log-file PATH            (offline)
    python3 -m healer heal     --repo OWNER/REPO --run ID [--apply]
    python3 -m healer heal     --log-file PATH --repo-path DIR [--apply]

Heal is dry-run by default: prints diagnosis + proposed unified diff,
changes nothing in the target repo, and appends to data/healer-log.json.
``--apply`` writes the fix files into --repo-path (or a temp checkout in
--repo mode) and then hands PR creation to healer.pr if available.

Exit codes: 0 diagnosed/healed, 2 refused, 1 error.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from healer.diagnose import diagnose
from healer.fixes import generate_fix, is_refusal

LOG_PATH = Path("data/healer-log.json")

# --- Worker A modules: import defensively (absent in this clone) ----------
try:  # pragma: no cover - depends on merged Worker A code
    from healer.parse import parse_log as _parse_log
except Exception:  # ImportError or partial merge
    _parse_log = None

try:  # pragma: no cover
    from healer import watch as _watch
except Exception:
    _watch = None


def _fallback_parse_log(text: str):
    """Minimal inline parse fallback for --log-file mode.

    Used ONLY when healer.parse (Worker A) is not present in this clone.
    Produces the same ParsedLog shape: steps / error_lines / annotations /
    raw_tail. Clearly marked so it is never mistaken for Worker A's parser.
    """
    import re

    ansi = re.compile(r"\x1b\[[0-9;]*m")
    ts = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s?")
    lines = [ts.sub("", ansi.sub("", ln)) for ln in text.splitlines()]
    error_lines, annotations = [], []
    for i, ln in enumerate(lines):
        if "##[error]" in ln:
            annotations.append(ln.replace("##[error]", "").strip())
            error_lines.append({"line_no": i + 1, "text": ln,
                                "context": lines[max(0, i - 2):i + 3]})
        elif re.search(r"(Error|FAILED|Traceback|Unable to|not found|403|timed out)", ln):
            error_lines.append({"line_no": i + 1, "text": ln,
                                "context": lines[max(0, i - 2):i + 3]})
    return {
        "steps": [{"name": "(offline log)", "lines": lines}],
        "error_lines": error_lines,
        "annotations": annotations,
        "raw_tail": "\n".join(lines[-120:]),
        "_fallback_parser": True,
    }


def parse_log(text: str):
    if _parse_log is not None:
        return _parse_log(text)
    return _fallback_parse_log(text)


# --------------------------------------------------------------------------
# Diagnosis log (data/healer-log.json, schema in SCHEMA.md)
# --------------------------------------------------------------------------

def append_log(entry: dict, log_path: Path = LOG_PATH) -> None:
    log_path = Path(log_path)
    data = {"version": 1, "generated": None, "entries": []}
    if log_path.is_file():
        try:
            existing = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("entries"), list):
                data = existing
        except (ValueError, OSError):
            pass  # corrupt log: start fresh rather than crash the heal
    data["version"] = 1
    data["generated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data.setdefault("entries", []).append(entry)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _log_entry(repo, run_id, run_url, diagnosis, action, pr_url=None):
    return {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": repo,
        "run_id": run_id,
        "run_url": run_url,
        "failure_class": diagnosis.get("failure_class"),
        "confidence": diagnosis.get("confidence"),
        "summary": diagnosis.get("summary"),
        "evidence": diagnosis.get("evidence", []),
        "action": action,
        "pr_url": pr_url,
        "outcome": "pending" if action == "pr_opened" else "n/a",
    }


# --------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------

def print_diagnosis(diagnosis) -> None:
    print(f"Failure class : {diagnosis.get('failure_class')}")
    print(f"Confidence    : {diagnosis.get('confidence')}")
    print(f"Summary       : {diagnosis.get('summary')}")
    if diagnosis.get("proposed_fix"):
        print(f"Proposed fix  : {diagnosis['proposed_fix']}")
    evidence = diagnosis.get("evidence") or []
    if evidence:
        print("Evidence:")
        for ln in evidence:
            print(f"  | {ln}")


def print_diff(fix_plan, repo_path) -> None:
    print(f"\nProposed change ({fix_plan['diff_lines']} changed lines): "
          f"{fix_plan['summary']}")
    for f in fix_plan["files"]:
        old_path = Path(repo_path) / f["path"] if repo_path else None
        old = (old_path.read_text(encoding="utf-8", errors="replace")
               if old_path and old_path.is_file() else "")
        diff = difflib.unified_diff(
            old.splitlines(keepends=True),
            f["new_content"].splitlines(keepends=True),
            fromfile=f"a/{f['path']}", tofile=f"b/{f['path']}",
        )
        sys.stdout.writelines(diff)
        print()


def _load_parsed(args):
    """Return (parsed, repo_label, run_id, run_url) or raise ValueError."""
    if getattr(args, "log_file", None):
        text = Path(args.log_file).read_text(encoding="utf-8", errors="replace")
        return parse_log(text), (args.repo or "(offline log)"), args.run, None
    if args.repo and args.run:
        if _watch is None:
            raise ValueError(
                "healer.watch (Worker A) is not available in this checkout; "
                "use --log-file for offline diagnosis."
            )
        logs = _watch.fetch_job_logs(args.repo, args.run, Path(".cache/logs"))
        text = "\n".join(logs.values()) if isinstance(logs, dict) else str(logs)
        run_url = f"https://github.com/{args.repo}/actions/runs/{args.run}"
        return parse_log(text), args.repo, args.run, run_url
    raise ValueError("Provide --log-file PATH, or --repo OWNER/REPO --run ID.")


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_watch(args) -> int:
    if not args.repo:
        print("watch requires --repo OWNER/REPO", file=sys.stderr)
        return 1
    if _watch is None:
        print("healer.watch (Worker A) is not available in this checkout.",
              file=sys.stderr)
        return 1
    runs = _watch.list_failed_runs(args.repo, limit=args.limit)
    if not runs:
        print(f"No failed runs for {args.repo}.")
        return 0
    for run in runs:
        print(f"#{run.get('id')}  {run.get('name')}  branch={run.get('branch')}  "
              f"{run.get('created_at')}  {run.get('url')}")
    return 0


def cmd_diagnose(args) -> int:
    try:
        parsed, repo, run_id, run_url = _load_parsed(args)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    diagnosis = diagnose(parsed, {"repo": repo})
    print_diagnosis(diagnosis)
    return 2 if diagnosis["failure_class"] == "unknown" else 0


def cmd_heal(args) -> int:
    try:
        parsed, repo, run_id, run_url = _load_parsed(args)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    diagnosis = diagnose(parsed, {"repo": repo})
    print_diagnosis(diagnosis)

    repo_path = Path(args.repo_path) if args.repo_path else None
    if repo_path is None:
        # --repo/--run mode without a local checkout: we can diagnose, but
        # fix generation needs materialised files. Say so plainly.
        print("\nNo --repo-path given: diagnosis only. Provide --repo-path DIR "
              "with the target repo files to generate/apply a fix.",
              file=sys.stderr)
        append_log(_log_entry(repo, run_id, run_url, diagnosis, "refused"),
                   Path(args.log) if args.log else LOG_PATH)
        return 2

    result = generate_fix(diagnosis, repo_path)
    log_path = Path(args.log) if args.log else LOG_PATH

    if is_refusal(result):
        print(f"\nRefused: {result['reason']}")
        append_log(_log_entry(repo, run_id, run_url, diagnosis, "refused"), log_path)
        return 2

    print_diff(result, repo_path)

    if not args.apply:
        print("Dry run: nothing changed. Re-run with --apply to write these files.")
        append_log(_log_entry(repo, run_id, run_url, diagnosis, "dry_run"), log_path)
        return 0

    # --apply: write files into the working copy, then PR transport.
    for f in result["files"]:
        dest = repo_path / f["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f["new_content"], encoding="utf-8")
        print(f"Wrote {f['path']}")

    pr_url = None
    try:
        from healer.pr import open_fix_pr  # Worker C
    except Exception:
        open_fix_pr = None
    if open_fix_pr is not None and args.repo and run_id:
        try:
            pr_url = open_fix_pr(args.repo, result, diagnosis, run_url, repo_path)
            print(f"Opened fix PR: {pr_url}")
        except Exception as exc:
            print(f"Files applied, but PR creation failed: {exc}", file=sys.stderr)
            append_log(_log_entry(repo, run_id, run_url, diagnosis, "dry_run"), log_path)
            return 1
    else:
        print("\nNext steps: review the change above, commit it on a branch "
              "(e.g. ci-healer/fix-<run>-<class>), push, and open a PR. "
              "PR transport (healer.pr) is not wired in this checkout / "
              "offline mode, so no PR was opened.")
    append_log(
        _log_entry(repo, run_id, run_url, diagnosis,
                   "pr_opened" if pr_url else "dry_run", pr_url),
        log_path,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="healer", description="CI Healer: diagnose and fix failed CI runs.")
    sub = p.add_subparsers(dest="command", required=True)

    w = sub.add_parser("watch", help="List recent failed runs")
    w.add_argument("--repo", help="OWNER/REPO")
    w.add_argument("--limit", type=int, default=10)
    w.set_defaults(func=cmd_watch)

    d = sub.add_parser("diagnose", help="Diagnose a failed run or log file")
    d.add_argument("--repo", help="OWNER/REPO")
    d.add_argument("--run", type=int, help="Workflow run id")
    d.add_argument("--log-file", help="Offline: path to a CI log file")
    d.set_defaults(func=cmd_diagnose)

    h = sub.add_parser("heal", help="Diagnose + propose/apply an allowlisted fix (dry-run default)")
    h.add_argument("--repo", help="OWNER/REPO")
    h.add_argument("--run", type=int, help="Workflow run id")
    h.add_argument("--log-file", help="Offline: path to a CI log file")
    h.add_argument("--repo-path", help="Local directory with the target repo files")
    h.add_argument("--apply", action="store_true",
                   help="Write fix files into --repo-path (default: dry-run)")
    h.add_argument("--log", help="Diagnosis log path (default data/healer-log.json)")
    h.set_defaults(func=cmd_heal)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
