# Changelog

## Unreleased

Fixed:

- Output is no longer lost when a command leaves a detached process holding the
  pipe open, like a daemon. `Sandbox.exec` returned the exit code with no output.

## 0.3.0 (2026-12-22)

Breaking:

- `Safety()` without a reviewer now denies `risky` tools, allowlist misses and
  rules that return `ask`. For the 0.2 behaviour use
  `Safety(hitl=lambda prompt: True)`. `auto_approve_risky=True` only lets `risky`
  tools through. The CLI behaves as before.
- Custom context objects must accept `fit(messages, provider, tools, log=None)`.
- `RunResult.steps` counts completed model turns. It was the index of the last
  one, so a one-turn run reported 0.

Fixed:

- An exception in a safety policy crashed the loop. It is now a logged denial.
- Invalid tool arguments, context compaction and the last answer of a run that was
  cut short were missing from the log (`tool_result` with `kind="invalid"`,
  `compact`, `degrade_answer`).
- `max_capture` also applies to the Docker sandbox.
- The deny-list missed `rm -r -f /` and `find / -delete`.
- The model is told when a call was denied because there is no reviewer.

## 0.2.0 (2026-10-21)

- A deny-list match is a hard block. Before, it asked the reviewer, and the default
  one always said yes.
- The local sandbox no longer inherits the host's environment variables.
- Timeouts kill the whole process tree.
- The CLI refuses to start without Docker unless `--no-docker` or `--approve` is
  given. New `--require-isolation`.
- `Agent.run_result()` returns a `RunResult`.
- `run_id` and `config_sha` in the log.
- CLI exit codes.
- Retries for 429, 5xx and network errors.
- `HUSK_TIMEOUT`, `HUSK_MAX_RETRIES` and `HUSK_PARAMS`.

## 0.1.0 (2026-10-14)

First version.
