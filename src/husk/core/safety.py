"""Safety rails: caps, timeout, a command policy, and an approval hook. See DECISIONS.md #8.

Generic/host-protecting only. A deny match is a HARD block (never approved); the
sandbox remains the real boundary -- the policy is a cheap tripwire and a HITL gate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

# Host-destructive patterns, matched against the joined argument leaves. The rm
# alternatives also cover POSIX, ~, and Windows/Git-Bash drive-root forms. This
# list catches the obvious spellings only: any rephrasing gets past it, so it is
# a tripwire, NOT a security boundary.
DEFAULT_DENY = (
    # rm with a force flag (flags in one token or several) on a host ROOT
    # (/, ~, a /c/ drive root, C:\ ...), not on an ordinary path.
    r"\brm\s+(?=(?:-[\w-]+\s+)*-[\w-]*f)(?:-[\w-]+\s+)+"
    r"['\"]?(?:/|~|/[A-Za-z]|[A-Za-z]:[\\/]?)['\"]?[\\/*]*\s*(?:$|[;&|])",
    r"\bfind\s+['\"]?[/~]['\"]?\s+-delete\b",  # unfiltered only: `find ~ -name x -delete` is cleanup
    r"\bmkfs\b",
    r"\bdd\s+if=.*\bof=/dev/",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",                          # fork bomb
    r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:shutdown|reboot|halt|poweroff)\b",
    r"(?i)\bformat(?:\.com)?\s+[a-z]:",
)
RISKY = "risky tool"


def _leaves(v):
    """Yield the string leaves of nested dicts/lists, so list-valued args are checked too."""
    if isinstance(v, dict):
        for x in v.values():
            yield from _leaves(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _leaves(x)
    else:
        yield str(v)


@dataclass
class Safety:
    """Caps and command policy applied by the loop.

    deny: patterns that HARD-block a call. allow: if set, every argument leaf
    must fullmatch one (a restriction; a miss forces review). rules: callables
    (tool, args)->'deny'|'ask'|'allow'|None for plugins to own trust for their
    own tools. hitl: callable(prompt)->bool reviewer. With none (the default)
    anything that needs review is denied; auto_approve_risky is the explicit
    opt-in that lets a merely `risky` tool run unreviewed (an allowlist miss or
    a rule's 'ask' is still denied).
    """

    max_steps: int = 12
    wall_clock_s: float = 300.0
    deny: tuple = DEFAULT_DENY
    allow: tuple = ()
    hitl: Callable[[str], bool] | None = None
    auto_approve_risky: bool = False
    max_output: int = 16000
    rules: list = field(default_factory=list)

    def __post_init__(self) -> None:
        self._deny = [re.compile(p) for p in self.deny]
        self._allow = [re.compile(p) for p in self.allow]

    def decide(self, tool, args: dict) -> tuple[str, str]:
        """Return (verdict, reason), verdict in {'deny','ask','allow'}; fixed precedence."""
        leaves = list(_leaves(args))
        hay = " ".join(leaves)
        verdicts = [r(tool, args) for r in self.rules]
        if any(p.search(hay) for p in self._deny) or "deny" in verdicts:
            return "deny", "host-destructive or disallowed action"
        if "ask" in verdicts:
            return "ask", "plugin rule"
        if self._allow and not all(any(p.fullmatch(leaf) for p in self._allow) for leaf in leaves):
            return "ask", "not allowlisted"
        if "allow" in verdicts:
            return "allow", "plugin rule"
        if tool.risky:
            return "ask", RISKY
        return "allow", "safe"

    def check(self, tool, args: dict) -> tuple[bool, str]:
        """Authorise a call. Deny is absolute; 'ask' consults hitl. Never raises."""
        try:
            if type(self).approve is not Safety.approve:  # preserve a subclass's override
                ok = bool(self.approve(tool, args))
                return ok, "custom" if ok else "policy: custom approve"
            verdict, reason = self.decide(tool, args)
            if verdict == "deny":
                return False, f"policy: {reason}"
            if verdict == "allow":
                return True, "safe"
            if self.hitl is None:  # no reviewer: fail closed, bar the explicit opt-in
                ok = self.auto_approve_risky and reason == RISKY
                return ok, "auto: risky" if ok else f"policy: {reason} (no reviewer)"
            return bool(self.hitl(f"Approve tool {tool.name!r} ({reason})? args={args!r}")), "hitl"
        except Exception as e:
            return False, f"policy: check raised {type(e).__name__}"

    def approve(self, tool, args: dict) -> bool:
        """Backward-compatible boolean decision."""
        return self.check(tool, args)[0]

    def describe(self) -> dict:
        return {"max_steps": self.max_steps, "wall_clock_s": self.wall_clock_s,
                "max_output": self.max_output, "deny": list(self.deny), "allow": list(self.allow),
                "rules": [getattr(r, "__name__", "rule") for r in self.rules],
                "hitl": self.hitl is not None, "auto_approve_risky": self.auto_approve_risky}
