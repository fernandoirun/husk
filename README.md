# husk

[![ci](https://github.com/fernandoirun/husk/actions/workflows/ci.yml/badge.svg)](https://github.com/fernandoirun/husk/actions/workflows/ci.yml)

**A minimal, domain-agnostic agent kernel: an LLM in a tool-using loop.**

`husk` is the thin shell around a language model that turns it from something
that *talks* into something that *acts*. The entire core is under 800 source
lines with a single runtime dependency, and that budget is enforced in CI. It is
a neutral foundation: domain-specific capabilities are added as plugins without
touching the core.

```
core SLOC: 776 / 800      runtime deps: 1 (httpx)      python: 3.11+
```

![The offline demo: the agent writes a script, runs it and reports the result, with every step in the audit trail](assets/demo.png)

<sub>`examples/file_ops_demo.py`, offline with a scripted model. Selected lines of the real output.</sub>

## Why

Most agent frameworks are tens of thousands of lines of scaffolding wrapped
around a loop that is, at heart, tiny. `husk` keeps only the loop and the
rails that make it safe and auditable, and makes everything else optional:

1. **Minimal.** Core ≤ 800 SLOC, ≤ 3 runtime dependencies. A test fails the
   build if either budget is exceeded.
2. **Plugin-extensible.** A tool is just a named, described, JSON-schema'd
   callable. Add capabilities by passing `Tool`s to the `Agent` — no registry,
   no base classes, no core changes.
3. **Safe by default.** The built-in `run` tool executes shell commands in an
   ephemeral Docker container. Without Docker it can fall back to a host
   subprocess, which is not isolated: the CLI makes you opt in, and library
   code refuses it with `Sandbox(require_isolation=True)`. Tools you add
   are plain Python callables and run in the host process. Around all of them:
   an iteration cap, a wall-clock cap, a generic command policy, and a
   human-in-the-loop approval hook.
4. **Auditable.** Every run writes a JSONL trail with an event for every model
   call (turns, context compaction, the degraded last answer) and every tool
   call (results, invalid calls, denials) — one JSON object per line.
5. **Multi-provider.** One client speaks the OpenAI-compatible
   `/chat/completions` shape, configured by three environment variables, so it
   targets any provider that exposes it (OpenAI, DeepSeek, Ollama…). The tests
   exercise it against a simulated HTTP transport only; no live provider is
   tested in CI.
6. **Open source.** MIT.

## Install

```bash
git clone https://github.com/fernandoirun/husk.git
cd husk
pip install -e ".[dev]"
```

Requires Python 3.11+. For real sandbox isolation, install Docker; without it,
the `husk` CLI only runs in a local fallback mode that you opt into. As a
library, `Sandbox()` falls back with a warning unless you pass
`require_isolation=True`.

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

Without Docker, `husk` refuses to run on the bare host unless you opt in with
`--no-docker` (accept host execution) or `--approve` (review each risky call).
`--require-isolation` refuses entirely unless the Docker sandbox is available.

### See it work with no API key

The offline demo drives the full loop with a scripted model — no key, no
network — so you can watch the mechanism end to end:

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

The loop is: send the conversation to the model; if it requests tool calls, run
them through the safety gate (the `run` tool executes in the sandbox) and feed
the results back; otherwise it produced a final answer and we stop. Iteration and time caps bound
every run and degrade gracefully (one last best-effort answer) instead of
hanging or erroring.

## Adding a tool (the plugin model)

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

That is the whole extension mechanism. A future domain layer (e.g. security
tooling) is just a package that ships more `Tool`s and hands them to the
`Agent` — the core stays frozen and tiny.

## Safety model

| Tier | Isolation                                                   | When                     |
|------|-------------------------------------------------------------|--------------------------|
| 1    | Ephemeral Docker container: no network, non-root, caps dropped, read-only rootfs, CPU/mem/PID caps | default (Docker present) |
| 0    | Host subprocess in a temp dir with a **scrubbed environment** (host vars, incl. the API key, are not inherited), bounded output, and a real process-group timeout — **no isolation**, warned | explicit fallback        |

The tests cover tier 0 and, with a stand-in for the `docker` CLI, tier 1's
output capture and exit-code handling. The container itself (its flags, the
in-container timeout) has no automated test.

On top of the sandbox:

- a step cap and a wall-clock cap, both with graceful degradation. The
  wall-clock cap is checked between turns, not enforced mid-call: a run can
  overshoot it by one model request plus that turn's tool calls (the shell tool
  has its own per-command timeout, 60 s by default);
- a command policy with fixed precedence — a **deny** match is a hard block
  (never auto-approved), an optional per-leaf **allowlist**, and plugin-supplied
  `rules` so a domain package can own trust for its own tools;
- a human-in-the-loop hook (`Safety(hitl=...)`, `--approve` on the CLI). With
  no reviewer, anything that needs review is denied: a `risky` tool, an
  allowlist miss, a rule that says `ask`. `Safety(auto_approve_risky=True)` is
  the explicit opt-in that lets a merely `risky` tool run unreviewed; the other
  two stay denied. The CLI sets it when `--approve` is absent, because the shell
  is its only tool.

Upgrading from 0.2: `Safety()` used to approve whatever needed review; since
0.3.0 it denies it. See [CHANGELOG.md](CHANGELOG.md).

The command policy is **not a security boundary**. Its deny-list matches a
few obvious host-destructive spellings (`rm -rf /`, `find / -delete`, `mkfs`…)
and any rephrasing gets past it. The Docker sandbox is the boundary; in local
mode (tier 0) there is none.

## Measurement & reproducibility

`Agent.run_result(task)` returns a `RunResult` — the final `answer`, the
termination `reason`, token `usage`, wall `elapsed_s`, tool `counts`, and any
structured `records` — so a benchmark harness can score coverage, cost and time
from one object. `Agent.run(task)` still returns just the answer string.

Every run writes one self-describing JSONL trace (`--log run.jsonl`): each event
carries a `run_id`; `run_start` includes a manifest with a `config_sha` (groups
sweeps by configuration, with no secrets) and the versions; `run_end` carries
the `RunResult` (everything but the message list). Pin `temperature`/`seed` via `HUSK_PARAMS` to make runs
as repeatable as the provider allows.

```json
{"event": "run_start", "run_id": "ab12…", "schema": 2, "config_sha": "…", "config": {…}}
{"event": "tool_call", "run_id": "ab12…", "tool": "run", "args": {"command": "ls"}}
{"event": "run_end", "run_id": "ab12…", "reason": "final", "usage": {…}, "counts": {…}}
```

The CLI exit code reflects the outcome: `0` final, `3` degraded (step/time
limit), `4` provider error, `2` refused to run unsandboxed.

## Development

```bash
pytest -q          # runs unit tests + the SLOC/dependency budget gate
```

## Roadmap

`husk` is the neutral core. Planned on top (as plugins, not core changes):
specialized tool layers, richer sandbox tiers, and verifiable-reward task
runners. The core's job is to stay small enough that it never needs rewriting.

## License

MIT — see [LICENSE](LICENSE).
