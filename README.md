# husk

[![ci](https://github.com/fernandoirun/husk/actions/workflows/ci.yml/badge.svg)](https://github.com/fernandoirun/husk/actions/workflows/ci.yml)

`husk` is a small agent kernel: it puts a language model in a loop where it can
use tools, for example to run shell commands. The core is under 800 source lines
and has a single runtime dependency. It isn't tied to any domain; what a domain
needs is added as plugins, without touching the core.

```
core SLOC: 776 / 800      runtime deps: 1 (httpx)      python: 3.11+
```

![The offline demo: the agent writes a script, runs it and reports the result, with every step in the audit trail](assets/demo.png)

<sub>`examples/file_ops_demo.py`, offline with a scripted model. Selected lines of the real output.</sub>

## Features

The loop inside an agent is quite small, but most agent frameworks put tens of
thousands of lines around it. `husk` keeps the loop and the parts that make it
safe and auditable, and the rest is optional.

- The core can't go over 800 SLOC or 3 runtime dependencies. A test in CI fails
  the build if it does.
- A tool is a Python callable with a name, a description and a JSON schema. You
  pass your `Tool`s to the `Agent`, without a registry or base classes.
- The built-in `run` tool executes shell commands in an ephemeral Docker
  container. Tools you add are plain Python callables and run in the host
  process.
- A generic command policy checks every tool call, and an approval hook lets a
  human review the calls that need it. Every run has an iteration cap and a
  wall-clock cap.
- The CLI writes a JSONL trail, one JSON object per line, with every model call
  (turns, context compaction, the last answer of a run that was cut short) and
  every tool call (results, invalid calls, denials).
- One client speaks the OpenAI-compatible `/chat/completions` shape, configured
  by three environment variables, so you can point it at any provider that
  exposes it (OpenAI, DeepSeek, Ollama…). The tests use a simulated HTTP
  transport only; no live provider is tested in CI.

## Install

```bash
git clone https://github.com/fernandoirun/husk.git
cd husk
pip install -e ".[dev]"
```

It needs Python 3.11+, and Docker if you want real isolation. Without Docker,
commands run in a host subprocess that is **not isolated**. The `husk` CLI only
does that if you opt in. As a library, `Sandbox()` falls back with a warning
unless you pass `require_isolation=True`.

## Quickstart

Configure a provider (any OpenAI-compatible endpoint):

```bash
export HUSK_BASE_URL="https://api.openai.com/v1"   # or DeepSeek, Ollama, …
export HUSK_API_KEY="sk-..."                         # blank for local servers
export HUSK_MODEL="gpt-4o-mini"
# optional: HUSK_TIMEOUT=120  HUSK_MAX_RETRIES=2  HUSK_PARAMS='{"temperature":0,"seed":7}'
# Ollama: set HUSK_CONTEXT_WINDOW to the model's num_ctx (it truncates silently otherwise)
```

Run an agent on a task:

```bash
husk "create a file hello.txt with 'hi', then show its contents" --log run.jsonl
```

Without Docker, add `--no-docker` (accept host execution) or `--approve` (review
each risky call); otherwise `husk` refuses to run. With `--require-isolation` it
only runs if the Docker sandbox is available.

### Offline demo

The demo runs the full loop with a scripted model, so it needs no API key and no
network connection:

```bash
python examples/file_ops_demo.py
```

## How it works

```
         task
          │
          ▼
   ┌──────────────┐   tools advertised    ┌──────────────┐
   │   Agent      │ ────────────────────▶ │  LLM provider│
   │  (the loop)  │ ◀──────────────────── │ (OpenAI-compat)
   └──────┬───────┘   assistant / calls   └──────────────┘
          │ tool_calls
          ▼
   ┌──────────────┐        runs inside     ┌──────────────┐
   │  Safety      │ ─ approve ──────────▶  │   Sandbox    │
   │ caps · HITL  │                        │  (ephemeral) │
   └──────────────┘                        └──────────────┘
          │  observations fed back into the loop
          ▼
     final answer  +  JSONL audit trail
```

The agent sends the conversation to the model. If the model asks for tool calls,
they go through the safety gate (the `run` tool executes in the sandbox) and the
results are sent back to the model. If it doesn't ask for any, that is the final
answer and the run stops. When a run reaches the iteration or time cap, the model
gets one last turn to answer with what it has, so the run doesn't hang or end in
an error.

## Adding a tool

```python
from husk import Agent, Tool
from husk.providers.openai_compat import OpenAICompatProvider

wiki = Tool(
    name="wordcount",
    description="Count the words in a piece of text.",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    func=lambda text: str(len(text.split())),
)

agent = Agent(OpenAICompatProvider(), [wiki], system="You are helpful.")
print(agent.run("How many words are in 'the quick brown fox'?"))
```

A domain layer (security tooling, for example) is a package with more `Tool`s
that it hands to the `Agent`.

## Safety model

| Tier | Isolation                                                   | When                     |
|------|-------------------------------------------------------------|--------------------------|
| 1    | Ephemeral Docker container: no network, non-root, caps dropped, read-only rootfs, CPU/mem/PID caps | default (Docker present) |
| 0    | Host subprocess in a temp dir with a scrubbed environment (host vars, incl. the API key, are not inherited), bounded output, and a real process-group timeout. **No isolation**, with a warning | explicit fallback        |

The tests cover tier 0 and, with a stand-in for the `docker` CLI, tier 1's
output capture and exit-code handling. The container itself (its flags, the
in-container timeout) has no automated test.

On top of the sandbox there are:

- a step cap and a wall-clock cap. The wall-clock cap is checked between turns,
  so a run can overshoot it by one model request plus that turn's tool calls (the
  shell tool has its own per-command timeout, 60 s by default);
- a command policy with fixed precedence. A deny match is a hard block and is
  never auto-approved. There is an optional per-leaf allowlist, and a plugin can
  supply `rules` for its own tools;
- an approval hook (`Safety(hitl=...)`, `--approve` on the CLI). With no
  reviewer, anything that needs review is denied: a `risky` tool, an allowlist
  miss, a rule that says `ask`. `Safety(auto_approve_risky=True)` lets a merely
  `risky` tool run unreviewed; the other two stay denied. The CLI sets it when
  `--approve` is absent, because the shell is its only tool.

Don't treat the command policy as a security boundary. Its deny-list matches a
few obvious host-destructive spellings (`rm -rf /`, `find / -delete`, `mkfs`…)
and any rephrasing gets past it. The isolation comes from the Docker sandbox, and
in local mode (tier 0) there is none.

Upgrading from 0.2: `Safety()` used to approve whatever needed review; since
0.3.0 it denies it. See [CHANGELOG.md](CHANGELOG.md).

## Results and logs

`Agent.run_result(task)` returns a `RunResult` with the final `answer`, the
termination `reason`, token `usage`, wall `elapsed_s`, tool `counts`, and any
structured `records`, so a benchmark harness can score coverage, cost and time
from one object. `Agent.run(task)` returns just the answer string.

The CLI writes one JSONL trace per run (`--log run.jsonl`). Each event carries a
`run_id`. `run_start` includes the versions and a manifest with a `config_sha`,
which groups sweeps by configuration and holds no secrets. `run_end` carries the
`RunResult`, except the message list. You can pin `temperature` and `seed` via
`HUSK_PARAMS` to make runs as repeatable as the provider allows.

```json
{"event": "run_start", "run_id": "ab12…", "schema": 2, "config_sha": "…", "config": {…}}
{"event": "tool_call", "run_id": "ab12…", "tool": "run", "args": {"command": "ls"}}
{"event": "run_end", "run_id": "ab12…", "reason": "final", "usage": {…}, "counts": {…}}
```

The CLI exit codes are `0` final, `3` degraded (step/time limit), `4` provider
error and `2` refused to run unsandboxed.

## Development

```bash
pytest -q          # runs unit tests + the SLOC/dependency budget gate
```

## Roadmap

These are planned as plugins, not as changes to the core: tool layers for
specific domains, more sandbox tiers, and task runners with a verifiable reward.

## License

MIT, see [LICENSE](LICENSE).
