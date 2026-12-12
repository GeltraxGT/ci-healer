# CI Healer

**Crazy Concepts #3** — a self-healing CI agent. It reads failing GitHub
Actions logs, diagnoses the failure with a rule-based engine, and opens a
fix PR carrying the diagnosis, log evidence, and verification steps. A human
reviews and merges every PR — the agent never auto-merges. Failures outside
its allowlist get a clear refusal report, not a guess.

Siblings: [#1 Ask My Repos](https://github.com/Geltrax69/ask-my-repos) ·
[#2 Commit Archaeologist](https://github.com/Geltrax69/commit-archaeologist) ·
**#3 CI Healer** (this repo)

![CI Healer dashboard](docs/screenshots/dashboard.png)

## Live demo

Seeded failure scenarios live in
[GeltraxGT/ci-healer-sandbox](https://github.com/GeltraxGT/ci-healer-sandbox)
— every failure there is intentional and labelled. The agent ran against
the real failed runs:

| Scenario | Diagnosis | Result |
|---|---|---|
| missing-dependency | `ModuleNotFoundError: requests` (0.95) | [Fix PR #1](https://github.com/GeltraxGT/ci-healer-sandbox/pull/1) — CI green |
| action-version | `actions/setup-python@v9` unresolvable (0.95) | [Fix PR #2](https://github.com/GeltraxGT/ci-healer-sandbox/pull/2) — CI green |
| workflow-config | Python `3.99` does not exist (0.93) | [Fix PR #3](https://github.com/GeltraxGT/ci-healer-sandbox/pull/3) — CI green |
| test-assertion | Failing test (0.90) | [Refusal report](https://github.com/GeltraxGT/ci-healer-sandbox/issues/4) — agent never edits tests |

Dashboard: https://geltraxgt.github.io/ci-healer/ (GitHub Pages; see the
domain note under Honest limits). Locally:

```bash
python3 -m http.server 8000   # then open http://localhost:8000/web/
```

## How it works

```
watch ──► parse ──► diagnose ──► fix ──► PR
  │         │          │           │        │
  │         │          │           │        └─ human reviews; never auto-merge
  │         │          │           └─ allowlisted generators, safety rails
  │         │          └─ rule-based classifier, evidence + confidence
  │         └─ structured log: steps, error lines, annotations
  └─ failed runs + job logs via GitHub API (cached)
```

Pure Python stdlib. No dependencies to install.

- **`healer/watch.py`** — lists failed Actions runs, fetches job logs
  (cached on disk, never refetched). Transport is `GITHUB_TOKEN` + urllib
  when a token is present, else the `gh` CLI.
- **`healer/parse.py`** — strips timestamps/ANSI, splits steps, surfaces
  `##[error]` lines, tracebacks and annotations with context.
- **`healer/diagnose.py`** — rule-based classification into
  `missing-dependency`, `import-error`, `syntax-error`, `test-assertion`,
  `workflow-config`, `action-version`, `permission-scope`,
  `network-flake`, or `unknown`. Every diagnosis carries the actual log
  lines as evidence and an honest confidence. An optional
  bring-your-own-key LLM hook (`OPENAI_API_KEY` / `ANTHROPIC_API_KEY`) can
  add a second opinion; it is off by default, never required, and its
  output is labelled LLM-sourced wherever shown. Everything else is rules.
- **`healer/fixes.py`** — fix generators, strictly allowlisted per class:
  add/pin a missing requirement, bump an unresolvable action to a
  known-good version, correct an invalid `python-version`, apply a known
  import rename. Anything else is refused with a reason.
- **`healer/pr.py`** — PR body formatting (diagnosis, fenced evidence,
  what changed and why, how to verify, link to the failed run) and the
  `gh`-based PR opener. Refusals get a formatted report instead.

Module contracts and the diagnosis-log format are in
[`SCHEMA.md`](SCHEMA.md). The dashboard (`web/`) renders
`data/healer-log.json` — real entries from demo runs only.

## Quickstart

Dry-run is the default everywhere; applying a fix is explicit.

```bash
# See recent failed runs
python3 -m healer watch --repo OWNER/REPO

# Diagnose one failed run (changes nothing)
python3 -m healer diagnose --repo OWNER/REPO --run RUN_ID

# Diagnose from a saved log file, fully offline
python3 -m healer diagnose --log-file path/to/job.log

# Heal: print diagnosis + proposed diff, change nothing
python3 -m healer heal --repo OWNER/REPO --run RUN_ID --repo-path path/to/checkout

# Heal for real: apply the fix and open a PR (human merges)
python3 -m healer heal --repo OWNER/REPO --run RUN_ID --repo-path path/to/checkout --apply
```

Exit codes: `0` diagnosed/healed, `2` refused, `1` error. Every heal
attempt appends to `data/healer-log.json`.

## Safety rails

- **Dry-run by default.** `--apply` is explicit.
- **Allowlist only.** Fixes exist for four narrow cases; everything else is
  refused with a clear report. Unknown actions are refused, not guessed.
- **Diff cap.** Fixes over 60 changed lines are refused.
- **Secrets are untouchable.** Any fix touching `.env*`, `*secret*`,
  `*credential*`, key files, or workflow `permissions:` blocks is refused —
  checked in the fixer and again in the PR opener.
- **Diagnose-only classes.** `permission-scope` and `network-flake` are
  explained, never "fixed". `test-assertion` is refused: failing tests mean
  the code or the test is wrong, and the agent edits neither.
- **Never auto-merges.** Every fix is a PR for a human.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

79 tests: log parsing, transport (mocked), diagnosis classification per
failure class on realistic log fixtures, fix generation, safety-rail
refusals, PR-body formatting, CLI offline modes. CI runs them on Python
3.10 and 3.12.

## Honest limits

- **Rules, not magic.** The classifier covers common, recognisable failure
  shapes. Novel failures land in `unknown` and are refused — by design.
- **Fixes are narrow.** Four allowlisted fix types. A missing dependency
  with an ambiguous package name, or a workflow error beyond an invalid
  Python version, gets a diagnosis and a refusal, not a guess.
- **Demo transport note.** In the build environment, plain `git push` is
  unavailable for this account, so the demo fix PRs were transported via
  the GitHub API under the owner token. Diagnosis and fix generation are
  the agent's own code running on the real failed-run logs; each PR body
  says so. The `gh`-based opener in `healer/pr.py` is the general route.
- **Pages domain note.** The dashboard is deployed to GitHub Pages, but the
  account's custom-domain routing currently redirects the `github.io` URL
  to a domain that does not serve it. The deployment itself is correct;
  the local one-command run above always works.
- **Snapshot log.** `data/healer-log.json` records the demo runs; it is
  appended by heal attempts, not a live feed.

## What it could become

- **A GitHub App** that watches every repo you own and opens fix PRs within
  minutes of a red build, with per-repo allowlist policy.
- **Flake archaeology:** join diagnosis history with
  [Commit Archaeologist](https://github.com/Geltrax69/commit-archaeologist)
  to tell "this broke in commit X" from "this flakes every Tuesday".
- **Retrieval-grounded fixes:** use
  [Ask My Repos](https://github.com/Geltrax69/ask-my-repos) to find how a
  similar failure was fixed before, and cite it in the PR.
- **Verified healing:** re-run the failed job on the fix branch and only
  then request review, with the green run linked as evidence.
- **An MCP/agent tool** so other agents can ask "why is CI red?" and get a
  cited diagnosis instead of a wall of logs.

## Licence

MIT.
