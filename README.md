# CI Healer

Crazy Concepts #3: a self-healing CI agent. It reads failing GitHub Actions
logs, diagnoses the failure with a rule-based engine, and opens a fix PR with
the diagnosis, log evidence, and verification steps. A human reviews and
merges every PR — the agent never auto-merges.

Sibling of [Ask My Repos](https://github.com/Geltrax69/ask-my-repos) (#1) and
[Commit Archaeologist](https://github.com/Geltrax69/commit-archaeologist) (#2).
Full README lands with the integration slice. See `SCHEMA.md` for module
contracts and the diagnosis-log format.

## Safety rails

- Dry-run is the default; applying a fix is explicit.
- Fixes are strictly allowlisted per failure class, with a max diff size cap.
- Never modifies secrets, credentials, or permission scopes.
- Never auto-merges. Out-of-allowlist failures get a clear refusal report,
  not a guess.

## Licence

MIT.
