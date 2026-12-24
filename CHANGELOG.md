# Changelog

## Unreleased

**Fixed**

- Output is no longer lost when a command leaves a detached process holding the
  pipe open (a daemon, a server started in its own session): `Sandbox.exec`
  returned the exit code with empty output.

## 0.3.0

**Breaking**

- `Safety()` no longer approves by default. With no reviewer (`hitl=None`, now
  the default) every action that needs review is denied: a `risky` tool, an
  allowlist miss, a rule that answers `ask`. To keep the 0.2 behaviour pass a
  reviewer explicitly (`Safety(hitl=lambda prompt: True)`), or use
  `Safety(auto_approve_risky=True)` to let merely `risky` tools run while the
  other two stay denied. The `husk` CLI is unchanged for its users: it sets
  `auto_approve_risky` unless `--approve` is given.
- `Context.fit` and `ask` take an optional `log` argument. A custom context
  object passed to `Agent` must accept `fit(messages, provider, tools, log=None)`.
- `RunResult.steps` counts completed model turns (it was the zero-based index
  of the last turn, so a run that answered on its first turn reported 0).

**Fixed**

- A safety policy that raises (a subclass's `approve`/`check`) is recorded as a
  denial instead of crashing the loop.
- The JSONL trail now has an event for invalid tool arguments
  (`tool_result`, `kind="invalid"`), for context compaction (`compact`) and for
  the degraded last answer (`degrade_answer`).
- The Docker tier bounds captured output like the local tier (`max_capture`).
- The deny-list also matches `rm` with the force flag in a separate token and
  an unfiltered `find / -delete`. It remains a tripwire, not a boundary.
- A call denied because no reviewer is configured tells the model so.

## 0.2.0

Policy enforcement, sandbox containment and run measurement. See
`DECISIONS.md` #13.
