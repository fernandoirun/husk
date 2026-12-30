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


def test_output_survives_a_detached_child_that_keeps_the_pipe_open(tmp_path):
    # Like a daemon: it leaves the process group, so the cleanup kill misses it,
    # and it inherits stdout, so the pipe never reaches EOF while it lives.
    script = tmp_path / "start_server.py"
    script.write_text(
        "import os, subprocess, sys\n"
        "print('server started', flush=True)\n"
        "detach = {'creationflags': 0x208} if os.name == 'nt' else {'start_new_session': True}\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'],\n"
        "                 stdout=sys.stdout, cwd=sys.prefix, **detach)\n", encoding="utf-8")
    with Sandbox(backend="local") as sb:
        t0 = time.monotonic()
        code, out = sb.exec(f'python "{script.as_posix()}"')
        elapsed = time.monotonic() - t0
    assert code == 0 and "server started" in out
    assert elapsed < 5  # did not wait for the child to exit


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


def _fake_docker(monkeypatch, script):
    """Stand in for the docker CLI: any `docker ...` call runs `python -c script`."""
    import subprocess
    import sys
    real = subprocess.Popen

    def popen(argv, *a, **kw):
        if argv[0] == "docker":
            argv = [sys.executable, "-c", script]
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", popen)
    sb = Sandbox(backend="docker", max_capture=50_000)
    sb._cid = "fake"  # as if __enter__ had started a container
    return sb


def test_docker_tier_output_is_bounded(monkeypatch):
    sb = _fake_docker(monkeypatch, "print('x'*5000000)")
    code, out = sb.exec("anything")
    assert code == 0 and len(out) < 120_000 and "bytes dropped" in out


def test_docker_tier_reports_kill_and_exit_code(monkeypatch):
    code, out = _fake_docker(monkeypatch, "import sys;print('partial');sys.exit(137)").exec("x", timeout=3)
    assert code == 124 and "partial" in out and "killed" in out
    code, out = _fake_docker(monkeypatch, "import sys;sys.stderr.write('oops');sys.exit(2)").exec("x")
    assert code == 2 and "oops" in out
