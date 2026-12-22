"""A generic shell tool. Every command goes through the Sandbox it is bound to
(a Docker container, or the unisolated local fallback if that was chosen);
output is truncated. The only tool the core ships with.
"""
from __future__ import annotations

from .base import Tool, clip

_PARAMS = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": "Shell command to run inside the isolated sandbox.",
        }
    },
    "required": ["command"],
}


def make_run_tool(sandbox, *, timeout: float = 60.0, max_output: int = 4000, risky: bool = True) -> Tool:
    """Build a ``run`` tool bound to a live :class:`~husk.sandbox.container.Sandbox`.

    risky defaults to True: shell execution always passes through the safety
    layer's approval path (denied unless a reviewer approves it or the caller
    set ``Safety(auto_approve_risky=True)``).
    """

    def run(command: str) -> str:
        code, out = sandbox.exec(command, timeout=timeout)
        return f"exit_code={code}\n{clip(out, max_output)}"

    return Tool(
        "run",
        "Run a shell command inside the isolated sandbox and return its combined "
        "stdout/stderr and exit code. Use this to create files, run programs, and "
        "inspect results.",
        _PARAMS,
        run,
        risky=risky,
    )
