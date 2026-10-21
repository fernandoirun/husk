"""Tool plugin interface + output helpers. See DECISIONS.md #5.

A tool is a named, described, JSON-schema'd callable. Adding one is the whole
plugin mechanism: construct a Tool (or use @tool) and hand it to the Agent.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(eq=False)
class Tool:
    """An LLM-callable capability.

    name: unique id the model emits (``[A-Za-z0-9_-]{1,64}``).
    description: tells the model when to use it (its only documentation).
    parameters: JSON Schema of the arguments (OpenAI function-calling format).
    func: implementation; receives validated kwargs and returns a str (or any
        JSON-serialisable value, which the kernel encodes before the model sees it).
    risky: if True, every call is routed through the safety approval path.
    """

    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    risky: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"invalid tool name {self.name!r}: must match [A-Za-z0-9_-]{{1,64}}")

    def spec(self) -> dict:
        """The OpenAI tool spec advertised to the model."""
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}

    def __call__(self, **kwargs: Any) -> Any:
        return self.func(**kwargs)


def tool(name: str, description: str, parameters: dict, *, risky: bool = False):
    """Decorator form of :class:`Tool`."""
    return lambda func: Tool(name, description, parameters, func, risky=risky)


def clip(text: str, limit: int) -> str:
    """Truncate text to `limit` chars keeping head and tail; `limit` <= 0 disables."""
    if limit <= 0 or len(text) <= limit:
        return text
    h = limit // 2
    return f"{text[:h]}\n...[{len(text) - limit} chars truncated]...\n{text[-h:]}"
