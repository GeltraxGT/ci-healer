# CI Healer — module contracts & schemas

Pipeline: **watch → diagnose → fix → PR**. Pure Python stdlib. `gh` CLI is
the only external tool (auth, API, PR creation). Optional bring-your-own-key
LLM diagnosis hook, off by default, never required.

## Modules

### `healer/watch.py` (Worker A)
- `list_failed_runs(repo: str, limit: int = 10) -> list[Run]`
  `Run = {id, name, branch, sha, url, created_at, conclusion, event}`
  via `gh api repos/{repo}/actions/runs?status=failure`.
- `fetch_job_logs(repo: str, run_id: int, cache_dir) -> dict[job_name, str]`
  via `gh api repos/{repo}/actions/runs/{id}/jobs` + per-job log endpoint.
  Cached under `.cache/logs/{repo-slug}/{run_id}/`. Never refetch cached logs.

### `healer/parse.py` (Worker A)
- `parse_log(text: str) -> ParsedLog`
  `ParsedLog = {steps: [{name, lines}], error_lines: [{line_no, text, context: [str]}],
  annotations: [str], raw_tail: str}`
  Strip timestamps/ANSI. Surface `##[error]` lines, tracebacks, and the last
  failing step.

### `healer/diagnose.py` (Worker B)
- `diagnose(parsed: ParsedLog, context: RepoContext) -> Diagnosis`
  `Diagnosis = {failure_class, confidence: float 0..1, evidence: [str],
  summary: str, proposed_fix: str | None}`
- Failure classes: `missing-dependency`, `import-error`, `syntax-error`,
  `test-assertion`, `workflow-config`, `action-version`,
  `permission-scope` (diagnose only), `network-flake` (diagnose only),
  `unknown` (refuse).
- Rule-based. Optional LLM hook `llm_diagnose()` only when an API key env var
  is present; result is labelled as LLM-sourced wherever shown.

### `healer/fixes.py` (Worker B)
- `generate_fix(diagnosis, repo_path: Path) -> FixPlan | Refusal`
  `FixPlan = {summary, files: [{path, new_content}], diff_lines: int}`
  `Refusal = {reason, failure_class}`
- Allowlist per class only (e.g. add/pin a requirement, correct an import,
  fix a workflow YAML key or action version, adjust the Python matrix).
- Safety rails (hard): max diff cap (default 60 changed lines); refuse any
  fix touching secrets/credentials/permission scopes (paths matching
  `.env*`, `*secret*`, `*credential*`, workflow `permissions:` blocks);
  refuse `permission-scope`, `network-flake`, `unknown` with a clear report.

### `healer/pr.py` (Worker C)
- `format_pr_body(diagnosis, fix_plan, run_url) -> str` — diagnosis, log
  evidence (fenced excerpts), what changed and why, how to verify, link to
  the failed run. States plainly: rule-based diagnosis, human review needed.
- `open_fix_pr(repo, fix_plan, diagnosis, run_url, workdir) -> pr_url`
  Branch `ci-healer/fix-{run_id}-{class}`, commit, push, `gh pr create`.
  Never merges.

### `healer/cli.py` (Worker B, wiring A+B+C)
- `python3 -m healer watch --repo OWNER/REPO`
- `python3 -m healer diagnose --repo OWNER/REPO --run ID`
- `python3 -m healer heal --repo OWNER/REPO --run ID [--apply]`
  Dry-run is the default: prints diagnosis + proposed diff, changes nothing.
  `--apply` opens the fix PR. Every heal attempt appends to the diagnosis log.

## Diagnosis log — `data/healer-log.json`

```json
{
  "version": 1,
  "generated": "2026-12-12T00:00:00Z",
  "entries": [
    {
      "ts": "ISO-8601",
      "repo": "Geltrax69/ci-healer-sandbox",
      "run_id": 123,
      "run_url": "https://github.com/.../actions/runs/123",
      "failure_class": "missing-dependency",
      "confidence": 0.95,
      "summary": "ModuleNotFoundError: No module named 'requests'",
      "evidence": ["log excerpt lines"],
      "action": "pr_opened | refused | dry_run",
      "pr_url": "https://github.com/.../pull/1 | null",
      "outcome": "fix-ci-green | pending | n/a"
    }
  ]
}
```

The dashboard (`web/`) renders this file: recent runs, class, confidence,
PR link, outcome. Real data from demo runs only — never fabricated entries.
