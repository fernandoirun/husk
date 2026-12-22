"""CLI wiring: the shell tool needs an explicit decision (opt-in or a reviewer)."""
import json

import pytest

from husk import cli
from conftest import FakeProvider, tool_call


class _Provider(FakeProvider):
    def __init__(self, **kw):
        super().__init__([
            {"role": "assistant", "tool_calls": [tool_call("c1", "run", command="echo hi")]},
            {"role": "assistant", "content": "done"},
        ])

    def close(self):
        pass


class _Tty:
    def __init__(self, answer):
        self.answer = answer

    def isatty(self):
        return True

    def readline(self):
        return self.answer


def _run(monkeypatch, tmp_path, *flags):
    monkeypatch.setattr(cli, "OpenAICompatProvider", _Provider)
    log = tmp_path / "run.jsonl"
    code = cli.main(["task", "--no-docker", "--log", str(log), *flags])
    return code, [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _kinds(events):
    return [e["event"] for e in events]


def test_cli_runs_the_shell_unattended(monkeypatch, tmp_path):
    code, events = _run(monkeypatch, tmp_path)
    assert code == 0 and "tool_call" in _kinds(events) and "denied" not in _kinds(events)
    assert events[0]["config"]["safety"]["auto_approve_risky"] is True  # the opt-in is in the manifest


@pytest.mark.parametrize("answer,ran", [("y\n", True), ("n\n", False)])
def test_cli_approve_asks_the_reviewer(monkeypatch, tmp_path, answer, ran):
    monkeypatch.setattr("sys.stdin", _Tty(answer))
    code, events = _run(monkeypatch, tmp_path, "--approve")
    assert code == 0 and ("tool_call" in _kinds(events)) is ran and ("denied" in _kinds(events)) is not ran


def test_cli_approve_without_a_terminal_denies(monkeypatch, tmp_path):
    code, events = _run(monkeypatch, tmp_path, "--approve")  # pytest's stdin is not a tty
    assert "denied" in _kinds(events) and "tool_call" not in _kinds(events)
