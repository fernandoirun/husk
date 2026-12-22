"""Measurement backbone: RunResult, run_id-stamped JSONL, config_sha, usage."""
import json
from collections import Counter

from husk import Agent, Safety, Tool
from conftest import FakeProvider, tool_call


class MeteredProvider(FakeProvider):
    """FakeProvider that also reports cumulative usage like the real one."""

    def __init__(self, script):
        super().__init__(script)
        self.usage = Counter()
        self.last_meta = {}

    def chat(self, messages, tools=None):
        self.usage.update(llm_calls=1, prompt_tokens=10, completion_tokens=4)
        return super().chat(messages, tools)


def echo_tool():
    return Tool("echo", "echo", {"type": "object", "properties": {"text": {"type": "string"}},
                                 "required": ["text"]}, lambda text: f"echoed:{text}")


def _events():
    evs = []
    p = MeteredProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="hi")]},
        {"role": "assistant", "content": "done"},
    ])
    res = Agent(p, [echo_tool()], system="s", logger=lambda ev, **kw: evs.append({"event": ev, **kw})).run_result("task")
    return res, evs


def test_run_result_fields():
    res, _ = _events()
    assert res.ok and res.reason == "final" and res.answer == "done"
    assert res.counts["tool_calls"] == 1 and res.counts["ok"] == 1
    assert res.usage["prompt_tokens"] == 20  # two chat calls * 10


def test_jsonl_is_self_describing_and_single_run():
    res, evs = _events()
    assert evs[0]["event"] == "run_start" and evs[-1]["event"] == "run_end"
    assert all(e["run_id"] == res.run_id for e in evs)  # one run_id throughout
    start = evs[0]
    assert start["schema"] == 2 and "config_sha" in start and "config" in start
    assert "api_key" not in json.dumps(start["config"])  # never leak secrets


def test_config_sha_stable_across_tasks_changes_with_config():
    def sha(task, **kw):
        p = MeteredProvider([{"role": "assistant", "content": "x"}])
        start = {}
        Agent(p, [echo_tool()], system="s", logger=lambda ev, **k: start.update(k) if ev == "run_start" else None,
              **kw).run_result(task)
        return start["config_sha"]
    assert sha("task A") == sha("task B")  # task is not part of the config
    assert sha("t", safety=Safety(max_steps=3)) != sha("t")  # config change moves the hash


def test_run_returns_answer_string():
    p = MeteredProvider([{"role": "assistant", "content": "hello"}])
    assert Agent(p, [echo_tool()], system="s").run("x") == "hello"


def test_provider_without_usage_gives_empty_usage():
    p = FakeProvider([{"role": "assistant", "content": "ok"}])  # no usage attribute
    res = Agent(p, [echo_tool()], system="s").run_result("x")
    assert res.usage == {} and res.ok


def _trail(provider, **kw):
    evs = []
    res = Agent(provider, [echo_tool()], system="s",
                logger=lambda ev, **f: evs.append({"event": ev, **f}), **kw).run_result("task")
    return res, evs


def test_invalid_arguments_leave_an_event():
    for bad in ("{not json", "[1]"):
        p = FakeProvider([
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "echo", "arguments": bad}}]},
            {"role": "assistant", "content": "ok"},
        ])
        res, evs = _trail(p)
        invalid = [e for e in evs if e["event"] == "tool_result" and e["kind"] == "invalid"]
        assert res.counts["invalid"] == 1 and len(invalid) == 1, bad
        assert invalid[0]["tool"] == "echo" and "JSON" in invalid[0]["output"]


def test_compaction_call_is_recorded():
    p = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="x" * 400)]},
        {"role": "assistant", "content": "SUMMARY"},   # the compaction call before turn 2
        {"role": "assistant", "content": "done"},
    ])
    p.context_window = 150
    from husk import Context
    res, evs = _trail(p, context=Context(keep_last=1))
    compact = [e for e in evs if e["event"] == "compact"]
    assert compact and compact[0]["content"] == "SUMMARY" and compact[0]["error"] is None
    assert all(e["run_id"] == res.run_id for e in evs)


def test_degraded_answer_call_is_recorded_even_when_it_fails():
    looping = {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="again")]}
    res, evs = _trail(FakeProvider([looping, {"role": "assistant", "content": "best effort"}]),
                      safety=Safety(max_steps=1))
    ans = [e for e in evs if e["event"] == "degrade_answer"]
    assert res.reason == "step_limit" and ans[0]["content"] == "best effort" and ans[0]["error"] is None

    class Down:
        context_window = 128000
        def chat(self, messages, tools=None):
            raise RuntimeError("503 upstream")
    res, evs = _trail(Down())
    ans = [e for e in evs if e["event"] == "degrade_answer"]
    assert res.reason == "provider_error" and "503 upstream" in ans[0]["error"]


def test_steps_counts_completed_model_turns():
    one = FakeProvider([{"role": "assistant", "content": "hello"}])
    assert _trail(one)[0].steps == 1                       # answered on the first turn
    two = FakeProvider([{"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="hi")]},
                        {"role": "assistant", "content": "done"}])
    res, evs = _trail(two)
    assert res.steps == 2 and evs[-1]["steps"] == 2
    looping = {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="again")]}
    assert _trail(FakeProvider([looping]), safety=Safety(max_steps=3))[0].steps == 3   # step_limit
    assert _trail(FakeProvider([looping]), safety=Safety(max_steps=0))[0].steps == 0   # never asked
