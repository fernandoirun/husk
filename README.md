# husk

[![ci](https://github.com/fernandoirun/husk/actions/workflows/ci.yml/badge.svg)](https://github.com/fernandoirun/husk/actions/workflows/ci.yml)

husk puts a language model in a loop with tools. You give it a task, the model asks to
run something, husk runs it in a container, sends back what came out, and that goes on
until the model has an answer or runs out of steps or time.

Agent frameworks usually have tens of thousands of lines around that loop. I set a limit
of 800 lines of code for the core, with a test that fails in CI if I go over it, and it's at 772 with
one dependency (httpx), so there isn't much room left. Whatever comes next goes outside,
like [husksec](https://github.com/fernandoirun/husksec), which is husk with security
tools and didn't need any change in here.

![A run of the offline demo: the agent writes a script and runs it](assets/demo.png)

<sub>`examples/file_ops_demo.py`, offline with a scripted model. Selected lines of the real output.</sub>

## Install

You need Python 3.11 or newer and, if you can, Docker running.

```bash
git clone https://github.com/fernandoirun/husk.git
cd husk
pip install -e ".[dev]"
```

Without Docker there's no isolation at all and the commands run on your machine, so the
CLI refuses to start unless you pass `--no-docker`, or `--approve` to say yes or no to
each command. Careful if you use it from Python, because there `Sandbox()` only prints a
warning and carries on. Pass `require_isolation=True` if you don't want that.

The tests are `pytest -q`, with a simulated provider and a fake `docker` command.

## Usage

It talks to anything with an OpenAI-style `/chat/completions`.

```bash
export HUSK_BASE_URL="https://api.openai.com/v1"   # or DeepSeek, Ollama, …
export HUSK_API_KEY="sk-..."                         # blank for local servers
export HUSK_MODEL="gpt-4o-mini"
# optional: HUSK_TIMEOUT=120  HUSK_MAX_RETRIES=2  HUSK_PARAMS='{"temperature":0,"seed":7}'
# Ollama: set HUSK_CONTEXT_WINDOW to the model's num_ctx (it truncates silently otherwise)
```

```bash
husk "create a file hello.txt with 'hi', then show its contents" --log run.jsonl
```

`run.jsonl` gets every model call and every tool call with what it returned, also the
ones that were denied, one JSON per line. The exit code is 0 if the agent finished, 3 if
it ran out of steps or time, 4 if the provider failed and 2 if husk refused to start.

If you only want to see it move, the demo in the picture works without a key:

```bash
python examples/file_ops_demo.py
```

## Your own tools

It only comes with a shell, `run`. Anything else is a function and a JSON schema:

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

These run in your own process, not in the container. If you call `agent.run_result(task)`
instead of `run` you also get the tokens, the time and why it stopped.

## Safety

The container has no network, a non-root user, a read-only filesystem and limits on CPU,
memory and processes. A run stops after 12 steps or 300 seconds unless you change it, and
the model gets one last turn to answer with what it has (the clock is only checked
between turns).

There's also a list of commands it won't run, like `rm -rf /` or `mkfs`. The first version
of husk asked for permission when it saw one of those and then answered yes to itself, so
it would have let `rm -rf /` through. Now they're blocked and nobody can approve them.
They are regular expressions though, and the same command written another way gets past,
so don't count on that list without the container.

Normal commands run without asking unless you use `--approve`. In the library it's the
other way round since 0.3.0, and `Safety()` without a reviewer denies every tool marked
as risky ([changelog](CHANGELOG.md)). The rest of the decisions are in
[DECISIONS.md](DECISIONS.md), in Spanish.

MIT, see [LICENSE](LICENSE).
