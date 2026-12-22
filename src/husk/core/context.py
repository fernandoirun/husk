"""Context management: keep the message list under the window. See DECISIONS.md #9.

When the conversation nears the model's context window we compact: keep the
system prompt, the task, and the most recent turns, and replace the middle with
a short LLM-written summary.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class RunResult:
    """The structured record of one run (spec item 6). ``answer`` is also what
    ``Agent.run`` returns; ``reason`` is the termination cause.

    reason: final | step_limit | timeout | provider_error
    steps: model turns completed (the degraded last answer is not a turn)
    usage: provider-reported token/time deltas (empty if unreported)
    counts: tool_calls, ok, error, invalid, denied
    records: structured (dict/list) tool results, kept verbatim
    """

    run_id: str
    answer: str
    reason: str
    steps: int = 0
    elapsed_s: float = 0.0
    usage: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    records: list = field(default_factory=list)
    score: float | None = None
    messages: list = field(default_factory=list, repr=False)

    @property
    def ok(self) -> bool:
        return self.reason == "final"


def estimate_tokens(messages: list, tools: list | None = None) -> int:
    """Rough token estimate (~4 chars/token) over everything sent; conservative."""
    return len(json.dumps([messages, tools or []], default=str)) // 4


def ask(provider, messages: list, prompt: str, fallback: str, tools: list | None = None,
        log=None, event: str = "aux_call") -> str:
    """Run one extra model turn for `prompt`; return its text or `fallback`. Never
    raises; the call (text used, error if any) is recorded as `event` through `log`."""
    text, err = fallback, None
    try:
        msg = provider.chat(messages + [{"role": "user", "content": prompt}], tools=tools or [])
        text = msg.get("content") or fallback
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    if log:
        log(event, content=text, error=err)
    return text


class Context:
    """Compacts the message list when it nears the provider's window.

    keep_last: trailing messages kept verbatim.
    threshold: fraction of the window at which compaction triggers.
    """

    def __init__(self, *, keep_last: int = 4, threshold: float = 0.8) -> None:
        self.keep_last = keep_last
        self.threshold = threshold

    def fit(self, messages: list, provider, tools: list | None = None, log=None) -> list:
        window = getattr(provider, "context_window", 128000)
        if estimate_tokens(messages, tools) < self.threshold * window:
            return messages
        system, head = messages[:1], messages[1:2]
        # The kept tail must not start on an orphan 'tool' message (the API
        # rejects one that does not follow its assistant 'tool_calls').
        cut = max(2, len(messages) - self.keep_last)
        while cut < len(messages) and messages[cut].get("role") == "tool":
            cut += 1
        middle, tail = messages[2:cut], messages[cut:]
        if not middle:
            return messages
        summary = ask(
            provider, system + head + middle,
            "Summarise the work so far in 200 words or fewer: the goal, what was tried, key "
            "results and facts, and open threads. Facts only, no preamble.",
            "(summary unavailable; older steps were omitted)", log=log, event="compact",
        )
        # Role 'user', not a second 'system': a non-leading system message is
        # dropped or rejected by some providers.
        note = {"role": "user", "content": "[earlier steps, compacted]\n" + summary}
        return system + head + [note] + tail
