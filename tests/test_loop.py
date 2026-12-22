from husk import Agent, Safety, Tool
from conftest import FakeProvider, tool_call


def echo_tool():
    return Tool(
        "echo", "echo text back",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        lambda text: f"echoed:{text}",
    )


def test_loop_runs_tool_then_returns_final_answer():
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="hi")]},
        {"role": "assistant", "content": "done"},
    ])
    agent = Agent(provider, [echo_tool()], system="s")
    answer = agent.run("say hi")

    assert answer == "done"
    # Second request must include the tool result from the first call.
    tool_msgs = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert tool_msgs and tool_msgs[0]["content"] == "echoed:hi"
    assert tool_msgs[0]["tool_call_id"] == "c1"


def test_unknown_tool_is_reported_not_raised():
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "nope")]},
        {"role": "assistant", "content": "ok"},
    ])
    agent = Agent(provider, [echo_tool()], system="s")
    agent.run("x")
    tool_msgs = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert "unknown tool" in tool_msgs[0]["content"]


def test_tool_exception_becomes_observation():
    def boom(**_):
        raise ValueError("kaboom")
    bad = Tool("bad", "", {"type": "object", "properties": {}}, boom)
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "bad")]},
        {"role": "assistant", "content": "recovered"},
    ])
    answer = Agent(provider, [bad], system="s").run("x")
    assert answer == "recovered"


def test_step_limit_triggers_graceful_finish():
    # Always asks for a tool -> never finishes on its own.
    looping = {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="again")]}
    final = {"role": "assistant", "content": "best effort answer"}
    provider = FakeProvider([looping, looping, final])
    agent = Agent(provider, [echo_tool()], system="s", safety=Safety(max_steps=2))
    answer = agent.run("loop forever")
    assert answer == "best effort answer"


def test_tool_call_without_id_gets_synthesized_id():
    # Some OpenAI-compatible servers omit the tool_call 'id'. We synthesize one
    # and echo it back consistently so multi-call turns stay valid.
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [
            {"type": "function", "function": {"name": "echo", "arguments": '{"text": "hi"}'}}]},
        {"role": "assistant", "content": "done"},
    ])
    answer = Agent(provider, [echo_tool()], system="s").run("x")
    assert answer == "done"
    tool_msgs = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert tool_msgs[0]["tool_call_id"] == "call_0_0"  # synthesized, non-empty


def test_arguments_as_dict_or_non_object_never_crash():
    def one(bad_args):
        return FakeProvider([
            {"role": "assistant", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "echo", "arguments": bad_args}}]},
            {"role": "assistant", "content": "ok"},
        ])
    # arguments already a dict (not a JSON string)
    p = one({"text": "hi"})
    assert Agent(p, [echo_tool()], system="s").run("x") == "ok"
    assert [m for m in p.calls[1] if m.get("role") == "tool"][0]["content"] == "echoed:hi"
    # arguments that parse to a non-object
    for bad in ("null", "[1]", '"x"'):
        p = one(bad)
        Agent(p, [echo_tool()], system="s").run("x")
        assert "JSON object" in [m for m in p.calls[1] if m.get("role") == "tool"][0]["content"]


def test_non_string_tool_return_is_coerced():
    dict_tool = Tool("d", "", {"type": "object", "properties": {}}, lambda: {"a": 1})
    none_tool = Tool("n", "", {"type": "object", "properties": {}}, lambda: None)
    for t, expect in ((dict_tool, '"a"'), (none_tool, "null")):
        p = FakeProvider([
            {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
                                                  "function": {"name": t.name, "arguments": "{}"}}]},
            {"role": "assistant", "content": "ok"},
        ])
        Agent(p, [t], system="s").run("x")
        assert expect in [m for m in p.calls[1] if m.get("role") == "tool"][0]["content"]


def test_huge_tool_output_is_clipped():
    big = Tool("big", "", {"type": "object", "properties": {}}, lambda: "x" * 100_000)
    p = FakeProvider([
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function",
                                              "function": {"name": "big", "arguments": "{}"}}]},
        {"role": "assistant", "content": "ok"},
    ])
    Agent(p, [big], system="s", safety=Safety(max_output=1000)).run("x")
    out = [m for m in p.calls[1] if m.get("role") == "tool"][0]["content"]
    assert len(out) < 2000 and "truncated" in out


def test_duplicate_tool_name_raises():
    import pytest
    with pytest.raises(ValueError, match="duplicate tool name"):
        Agent(FakeProvider([]), [echo_tool(), echo_tool()], system="s")


def test_invalid_tool_name_raises():
    import pytest
    with pytest.raises(ValueError, match="invalid tool name"):
        Tool("read file", "", {"type": "object", "properties": {}}, lambda: "")
    with pytest.raises(ValueError):
        Tool("a" * 65, "", {"type": "object", "properties": {}}, lambda: "")


def test_tool_call_without_name_is_reported():
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {}}]},
        {"role": "assistant", "content": "ok"},
    ])
    Agent(provider, [echo_tool()], system="s").run("x")
    tool_msgs = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert "missing a function name" in tool_msgs[0]["content"]


def test_provider_error_degrades_instead_of_raising():
    class Flaky:
        context_window = 128000
        def __init__(self):
            self.n = 0
        def chat(self, messages, tools=None):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("429 rate limited")
            return {"role": "assistant", "content": "degraded answer"}
    answer = Agent(Flaky(), [echo_tool()], system="s").run("x")
    assert answer == "degraded answer"


def test_safety_denies_risky_tool_without_approval():
    risky = Tool("danger", "", {"type": "object", "properties": {}}, lambda: "ran", risky=True)
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "danger")]},
        {"role": "assistant", "content": "ok"},
    ])
    agent = Agent(provider, [risky], system="s", safety=Safety(hitl=lambda prompt: False))
    agent.run("x")
    tool_msgs = [m for m in provider.calls[1] if m.get("role") == "tool"]
    assert "denied" in tool_msgs[0]["content"]


def test_policy_that_raises_is_denied_and_recorded():
    class Broken(Safety):
        def check(self, tool, args):
            raise RuntimeError("policy backend down")

    class BrokenApprove(Safety):
        def approve(self, tool, args):
            raise RuntimeError("policy backend down")

    for safety in (Broken(), BrokenApprove()):
        events = []
        provider = FakeProvider([
            {"role": "assistant", "tool_calls": [tool_call("c1", "echo", text="hi")]},
            {"role": "assistant", "content": "ok"},
        ])
        res = Agent(provider, [echo_tool()], system="s", safety=safety,
                    logger=lambda ev, **kw: events.append((ev, kw))).run_result("x")
        assert res.answer == "ok" and res.counts["denied"] == 1
        denied = [kw for ev, kw in events if ev == "denied"]
        assert len(denied) == 1 and "RuntimeError" in denied[0]["why"]


def test_denial_without_a_reviewer_says_so_to_the_model():
    risky = Tool("danger", "", {"type": "object", "properties": {}}, lambda: "ran", risky=True)
    provider = FakeProvider([
        {"role": "assistant", "tool_calls": [tool_call("c1", "danger"), tool_call("c2", "danger", x="rm -rf /")]},
        {"role": "assistant", "content": "ok"},
    ])
    risky.parameters["additionalProperties"] = True
    Agent(provider, [risky], system="s").run("x")       # default Safety: nobody to ask
    first, second = [m["content"] for m in provider.calls[1] if m.get("role") == "tool"]
    assert "no reviewer is configured" in first and "host-destructive" not in first
    assert "host-destructive" in second                 # a real deny match keeps its own message
