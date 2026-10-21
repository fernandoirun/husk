"""Local-backend sandbox tests (run on Windows and Linux CI). No Docker needed."""
import time

from husk.sandbox.container import Sandbox

PY = "python -c \"import os;print(os.environ.get('HUSK_TEST_SECRET','MISSING'))\""


def test_env_is_scrubbed(monkeypatch):
    monkeypatch.setenv("HUSK_TEST_SECRET", "sosecret")
    with Sandbox(backend="local") as sb:
        code, out = sb.exec(PY)
    assert "MISSING" in out and "sosecret" not in out  # host env not inherited


def test_home_is_the_workdir():
    with Sandbox(backend="local") as sb:
        code, out = sb.exec("python -c \"import os;print(os.environ.get('HOME'))\"")
        assert sb._work in out


def test_command_script_not_visible_in_workdir():
    with Sandbox(backend="local") as sb:
        code, out = sb.exec("python -c \"import os;print(os.listdir('.'))\"")
    assert "_husk_cmd" not in out  # the script lives outside the agent-visible cwd


def test_real_timeout_kills_a_slow_command():
    with Sandbox(backend="local") as sb:
        t0 = time.monotonic()
        code, out = sb.exec("python -c \"import time;time.sleep(30)\"", timeout=2)
        elapsed = time.monotonic() - t0
    assert code == 124 and elapsed < 10 and "timeout" in out


def test_output_is_bounded():
    with Sandbox(backend="local", max_capture=50_000) as sb:
        code, out = sb.exec("python -c \"print('x'*5000000)\"")
    assert len(out) < 120_000 and "bytes dropped" in out


def test_exec_before_enter_raises():
    import pytest
    with pytest.raises(RuntimeError, match="not started"):
        Sandbox(backend="local").exec("echo hi")


def test_require_isolation_without_docker_raises():
    import pytest
    with pytest.raises(RuntimeError, match="isolation required"):
        Sandbox(backend="local", require_isolation=True)


def test_describe_reports_not_isolated_on_local():
    with Sandbox(backend="local") as sb:
        d = sb.describe()
    assert d["backend"] == "local" and d["isolated"] is False
