"""The agent loop: think -> act -> observe -> repeat. See DECISIONS.md #5, #6, #12.

An agent is an LLM in a loop with tools: send the conversation; if the model
requests tool calls, run them (safely, in the sandbox) and feed the results
back; otherwise it produced a final answer. Invariants: a bad tool call or
return never crashes the loop; a provider error degrades to a best-effort
answer; and every run yields one RunResult and one self-describing JSONL trace.
"""
from __future__ import annotations

import hashlib
import json
import platform
import time
from collections import Counter
from uuid import uuid4

from ..tools.base import clip
from .context import Context, RunResult, ask
from .safety import Safety


class Agent:
    def __init__(self, provider, tools, *, system, safety=None, context=None, logger=None, meta=None):
        self.provider = provider
        self.tools: dict = {}
        for t in tools:
            if t.name in self.tools:
                raise ValueError(f"duplicate tool name {t.name!r}")
            self.tools[t.name] = t
        self.system = system
        self.safety = safety or Safety()
        self.context = context or Context()
        self.log = logger or (lambda event, **kw: None)
        self.meta = meta  # caller environment config (sandbox, plugin versions) for the manifest

    def _tool_specs(self) -> list:
        return [t.spec() for t in self.tools.values()]

    def config(self) -> dict:
        """The run manifest: everything needed to group/reproduce a run (no secrets)."""
        prov = self.provider.describe() if hasattr(self.provider, "describe") else {"class": type(self.provider).__name__}
        return {"system": self.system, "tools": self._tool_specs(),
                "safety": self.safety.describe() if hasattr(self.safety, "describe") else {},
                "context": getattr(self.context, "__dict__", {}), "provider": prov, "meta": self.meta}

    def run(self, task: str) -> str:
        """Run the agent and return the final answer string (RunResult.answer)."""
        return self.run_result(task).answer

    def run_result(self, task: str) -> RunResult:
        """Run the agent and return a full RunResult. Reentrant: no per-run state on self."""
        rid = uuid4().hex[:12]
        def log(ev, **kw): self.log(ev, run_id=rid, **kw)
        counts: Counter = Counter()
        records: list = []
        messages = [{"role": "system", "content": self.system}, {"role": "user", "content": task}]
        start = time.monotonic()
        usage = getattr(self.provider, "usage", None)
        u0 = Counter(usage) if usage is not None else None
        cfg = self.config()
        sha = hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:16]
        try:
            from .. import __version__ as hv
        except Exception:
            hv = "dev"
        log("run_start", schema=2, husk=hv, python=platform.python_version(),
            task=task, config_sha=sha, config=cfg)

        def end(answer, reason, step):
            res = RunResult(run_id=rid, answer=answer, reason=reason, steps=step,
                            elapsed_s=round(time.monotonic() - start, 3),
                            usage=dict(Counter(usage) - u0) if u0 is not None else {},
                            counts=dict(counts), records=records, messages=messages)
            log("run_end", answer=answer, reason=reason, steps=step, elapsed_s=res.elapsed_s,
                usage=res.usage, counts=res.counts, records=records, score=res.score)
            return res

        done = 0  # model turns completed; reported as RunResult.steps
        for step in range(self.safety.max_steps):
            if time.monotonic() - start > self.safety.wall_clock_s:
                return end(self._finish(messages, "timeout", log), "timeout", done)
            specs = self._tool_specs()
            messages = self.context.fit(messages, self.provider, specs, log=log)
            try:
                msg = self.provider.chat(messages, tools=specs)
            except Exception as e:
                log("provider_error", step=step, error=f"{type(e).__name__}: {e}")
                return end(self._finish(messages, "provider_error", log), "provider_error", done)
            messages.append(msg)
            done = step + 1
            calls = msg.get("tool_calls") or []
            log("assistant", step=step, content=msg.get("content"),
                tool_calls=[(c.get("function") or {}).get("name") for c in calls],
                message=msg, meta=getattr(self.provider, "last_meta", None))
            if not calls:
                return end(msg.get("content") or "", "final", done)
            for i, call in enumerate(calls):
                if not call.get("id"):  # some OpenAI-compatible servers omit ids
                    call["id"] = f"call_{step}_{i}"
                result = self._dispatch(call, log, counts, records)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        return end(self._finish(messages, "step_limit", log), "step_limit", done)

    def _dispatch(self, call: dict, log, counts: Counter, records: list) -> str:
        """Validate, authorise and execute one tool call. Never raises."""
        counts["tool_calls"] += 1
        fn = (call.get("function") if isinstance(call, dict) else None) or {}
        name = fn.get("name")
        tool = self.tools.get(name)
        if tool is None:
            which = "tool_call missing a function name" if not name else f"unknown tool {name!r}"
            counts["invalid"] += 1
            log("tool_result", tool=name, kind="invalid", output=which)
            return f"error: {which}; available tools: {', '.join(self.tools)}"

        raw = fn.get("arguments")
        try:
            args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            bad = None if isinstance(args, dict) else "arguments must be a JSON object"
        except (TypeError, ValueError) as e:
            bad = f"arguments were not valid JSON: {e}"
        if bad:
            counts["invalid"] += 1
            log("tool_result", tool=name, kind="invalid", output=bad)
            return f"error: {bad}"

        # Drop kwargs the schema does not declare (a model sometimes invents some).
        props = tool.parameters.get("properties")
        extra = [] if props is None or tool.parameters.get("additionalProperties") else [k for k in args if k not in props]
        args = {k: v for k, v in args.items() if k not in extra}

        try:
            ok, why = self.safety.check(tool, args) if hasattr(self.safety, "check") else (self.safety.approve(tool, args), "approve")
        except Exception as e:  # a policy that raises is a denial, never a crash
            ok, why = False, f"policy: check raised {type(e).__name__}"
        if not ok:
            counts["denied"] += 1
            log("denied", tool=name, args=args, why=why)  # the reason/pattern stays in the log only
            by = ("the human reviewer" if why == "hitl" else
                  "the safety policy: it needs review and no reviewer is configured for this run; "
                  "do not retry it" if why.endswith("(no reviewer)") else
                  "the safety policy (host-destructive or disallowed action); do not retry variants of it")
            return f"error: action denied by {by}"

        log("tool_call", tool=name, args=args)
        t0 = time.monotonic()
        try:
            out = tool(**args)
        except Exception as e:  # a tool must never crash the loop
            counts["error"] += 1
            out = f"error: tool raised {type(e).__name__}: {e}"
            log("tool_result", tool=name, kind="error", output=out)
            return out
        if isinstance(out, (dict, list)):  # keep structured results verbatim in the record
            records.append({"tool": name, "data": out})
        if not isinstance(out, str):
            out = json.dumps(out, ensure_ascii=False, default=str)
        out = clip(out, self.safety.max_output)
        if extra:
            out += f"\n[husk] ignored undeclared arguments: {', '.join(extra)}"
        counts["ok"] += 1
        log("tool_result", tool=name, kind="ok", output=out, elapsed_s=round(time.monotonic() - t0, 3))
        return out

    def _finish(self, messages: list, reason: str, log) -> str:
        """Graceful degradation: best-effort answer, falling back to partial work."""
        log("degrade", reason=reason)
        fallback = next((m["content"] for m in reversed(messages)
                         if m.get("role") == "assistant" and m.get("content")), f"[stopped: {reason}]")
        prompt = (f"[husk] Budget exhausted ({reason}). Do not call tools. Give your best "
                  "final answer now from what you already know.")
        return ask(self.provider, self.context.fit(messages, self.provider, [], log=log), prompt, fallback,
                   log=log, event="degrade_answer")
