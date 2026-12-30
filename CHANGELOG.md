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
  allowlist miss, a rule that answers `ask`. To keep the 0.2 behaviour, pass a
  reviewer that always says yes (`Safety(hitl=lambda prompt: True)`). With
  `Safety(auto_approve_risky=True)`, merely `risky` tools run and the other two
  stay denied. The `husk` CLI is unchanged for its users: it sets
  `auto_approve_risky` unless `--approve` is given.
- `Context.fit` and `ask` take an optional `log` argument. A custom context
  object passed to `Agent` must accept `fit(messages, provider, tools, log=None)`.
- `RunResult.steps` counts completed model turns. Before, it was the zero-based
  index of the last turn, so a run that answered on its first turn reported 0.

**Fixed**

- If a safety policy raises an exception (a subclass's `approve`/`check`), the
  call is denied and logged. Before, it crashed the loop.
- The JSONL trail now has an event for invalid tool arguments
  (`tool_result`, `kind="invalid"`), for context compaction (`compact`) and for
  the degraded last answer (`degrade_answer`).
- The Docker tier bounds captured output like the local tier (`max_capture`).
- The deny-list also matches `rm` with the force flag in a separate token and
  an unfiltered `find / -delete`.
- When a call is denied because there is no reviewer, the model is told so.

## 0.2.0

A deny match can no longer be approved, the local sandbox stops inheriting the
host's environment, and `Agent.run_result()` returns the measurements of a run.
The full list is in `DECISIONS.md` #13.
