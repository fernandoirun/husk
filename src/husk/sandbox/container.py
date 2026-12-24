"""Ephemeral, isolated execution sandbox. See DECISIONS.md #7.

Tier 1 (Docker): a throwaway container -- no network, non-root, caps dropped,
read-only rootfs with writable tmpfs, CPU/memory/PID limited, auto-removed, and
the same bounded output capture as tier 0. The real isolation boundary.

Tier 0 (local fallback): a subprocess in a temp workdir with a SCRUBBED
environment (host vars are not inherited, so secrets like the API key never
reach model commands), a bounded output capture, and a real timeout that kills
the whole process group. It has NO isolation and warns loudly; use it only for
development or with an explicit opt-in.

Docker is driven via its CLI, keeping the one-dependency budget (httpx).
"""
from __future__ import annotations

import collections
import contextlib
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading

_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
_ENV_KEEP = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TERM")
_UTF8 = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def has_docker() -> bool:
    """True only if the docker CLI exists AND the daemon answers."""
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _pick_local_shell() -> tuple[str, bool]:
    """Return (shell-executable, is_posix) for the local fallback shell."""
    sh = shutil.which("sh") or shutil.which("bash")
    if sh:
        return sh, True
    return ("cmd", False) if os.name == "nt" else ("sh", True)


def _force_rm(func, path, _exc):
    """Clear a read-only bit and retry a failed removal; warn if it still fails."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        sys.stderr.write(f"husk: WARNING - could not remove {path}; sandbox may have leaked\n")


def _kill_tree(p: subprocess.Popen) -> None:
    """Kill the process group of p (reaps backgrounded children). Best effort."""
    with contextlib.suppress(OSError):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        p.kill()


def _pump(stream, cap: int, out: dict, lock) -> None:
    """Drain `stream` into a bounded head+tail buffer (memory-safe on floods).
    `out` is current after every chunk: EOF may never come if a detached child
    keeps the pipe open, so read it under `lock`."""
    half, head, tail, tail_len, total = cap // 2, bytearray(), collections.deque(), 0, 0
    while True:
        chunk = stream.read1(65536)  # read() would block until 64 KiB or EOF
        if not chunk:
            break
        with lock:
            total += len(chunk)
            if len(head) < half:
                take = half - len(head)
                head += chunk[:take]
                chunk = chunk[take:]
            if chunk:
                tail.append(chunk)
                tail_len += len(chunk)
                while tail_len > half and len(tail) > 1:
                    tail_len -= len(tail.popleft())
            out.update(head=head, tail=tail, total=total)


def _bounded_run(argv, cwd, env, timeout, cap) -> tuple[int | None, bytes]:
    """Run argv with a real timeout and bounded output. code is None on timeout."""
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **_GROUP)
    buf, lock = {}, threading.Lock()
    pump = threading.Thread(target=_pump, args=(p.stdout, cap, buf, lock), daemon=True)
    pump.start()
    try:
        code = p.wait(timeout)
    except subprocess.TimeoutExpired:
        code = None
    _kill_tree(p)  # reap orphans even on a clean exit, so none keep the pipe/cwd
    pump.join(2)
    with lock:
        head, tail, total = bytes(buf.get("head", b"")), b"".join(buf.get("tail", ())), buf.get("total", 0)
    dropped = total - len(head) - len(tail)
    mid = f"\n...[{dropped} bytes dropped]...\n".encode() if dropped > 0 else b""
    return code, head + mid + tail


class Sandbox:
    """Context manager owning one ephemeral execution environment."""

    def __init__(self, *, image="python:3.11-slim", network=False, workdir="/work", backend="auto",
                 cpus="1", memory="512m", pids=256, setup_timeout=120.0,
                 env_passthrough=(), max_capture=1 << 20, require_isolation=False):
        self.image, self.network, self.workdir = image, network, workdir
        self.cpus, self.memory, self.pids, self.setup_timeout = cpus, memory, pids, setup_timeout
        self.env_passthrough, self.max_capture = tuple(env_passthrough), max_capture
        self.backend = ("docker" if has_docker() else "local") if backend == "auto" else backend
        if require_isolation and self.backend != "docker":
            raise RuntimeError("isolation required but Docker is unavailable")
        self._cid: str | None = None
        self._tmp: str | None = None
        self._work: str | None = None
        self._shell_bin, self._posix = "sh", True

    @property
    def shell_hint(self) -> str:
        if self.backend == "docker":
            return f"a POSIX shell (sh) inside the {self.image} Linux container"
        if self._posix:
            return "a POSIX shell (sh/bash)"
        return "Windows cmd.exe -- use cmd syntax (type, dir, set), not POSIX tools like cat/ls"

    def describe(self) -> dict:
        """Isolation facts for the run manifest."""
        d = {"backend": self.backend, "isolated": bool(self._cid), "shell": self.shell_hint, "network": self.network}
        if self._cid:
            d.update(image=self.image, cpus=self.cpus, memory=self.memory, pids=self.pids)
        return d

    # -- lifecycle --------------------------------------------------------
    def __enter__(self) -> "Sandbox":
        if self.backend == "docker":
            self._cid = self._sh([
                "docker", "run", "-d", "--rm",
                "--network", "bridge" if self.network else "none",
                "--user", "1000:1000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only",
                "--tmpfs", f"{self.workdir}:rw,uid=1000,gid=1000,size=64m",
                "--tmpfs", "/tmp:rw,uid=1000,gid=1000,size=64m",
                f"--cpus={self.cpus}", f"--memory={self.memory}", f"--pids-limit={self.pids}",
                "-e", "HOME=/tmp", "-e", "PYTHONUTF8=1", "-e", "PYTHONIOENCODING=utf-8",
                "-w", self.workdir, self.image, "sleep", "86400",
            ]).strip()
        else:
            self._shell_bin, self._posix = _pick_local_shell()
            self._tmp = tempfile.mkdtemp(prefix="husk-")
            self._work = os.path.join(self._tmp, "work")
            os.mkdir(self._work)
            os.mkdir(os.path.join(self._tmp, "tmp"))
            sys.stderr.write(
                "husk: WARNING - running WITHOUT container isolation (docker not available). "
                "Commands run on the host in a temp dir with a scrubbed environment.\n"
            )
        return self

    def __exit__(self, *exc) -> None:
        if self._cid:
            subprocess.run(["docker", "rm", "-f", self._cid], capture_output=True)
        elif self._tmp:
            shutil.rmtree(self._tmp, onerror=_force_rm)
            if os.path.isdir(self._tmp):
                sys.stderr.write(f"husk: WARNING - ephemeral sandbox dir not fully removed: {self._tmp}\n")

    # -- execution --------------------------------------------------------
    def exec(self, command: str, timeout: float = 60.0) -> tuple[int, str]:
        """Run a shell command in the sandbox. Returns (exit_code, output)."""
        if not (self._cid or self._tmp):
            raise RuntimeError("Sandbox not started: use `with Sandbox() as sb: sb.exec(...)`")
        if self._cid:
            argv = ["docker", "exec", self._cid, "timeout", "-s", "KILL", str(timeout), "sh", "-c", command]
            # Same bounded capture as the local tier; the client gets 5 s of grace
            # over the in-container timeout before it is killed too.
            code, raw = _bounded_run(argv, None, None, timeout + 5, self.max_capture)
            out = raw.decode("utf-8", "replace")
            if code is None:
                return 124, out + f"\n[timeout after {timeout}s]"
            if code == 137:  # 128+SIGKILL: timeout, or out-of-memory
                return 124, out + f"\n[killed (timeout {timeout}s or memory limit {self.memory})]"
            return code, out

        # local fallback: scrubbed env, bounded output, real process-group kill
        ext, nl = ("sh", "\n") if self._posix else ("cmd", "\r\n")
        script = os.path.join(self._tmp, f"_husk_cmd.{ext}")  # outside the agent-visible workdir
        with open(script, "w", encoding="utf-8", newline=nl) as f:
            f.write(("" if self._posix else "@echo off\n") + command + "\n")
        argv = [self._shell_bin, script] if self._posix else ["cmd", "/c", script]
        tmp = os.path.join(self._tmp, "tmp")
        env = {k: os.environ[k] for k in (*_ENV_KEEP, *self.env_passthrough) if k in os.environ}
        env.update(HOME=self._work, USERPROFILE=self._work, TEMP=tmp, TMP=tmp, TMPDIR=tmp, **_UTF8)
        code, raw = _bounded_run(argv, self._work, env, timeout, self.max_capture)
        out = raw.decode("oem" if (os.name == "nt" and not self._posix) else "utf-8", "replace")
        if code is None:
            return 124, out + f"\n[timeout after {timeout}s]"
        return code, out

    def _sh(self, argv: list) -> str:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=self.setup_timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"sandbox setup timed out after {self.setup_timeout}s "
                               "(image pull or docker daemon unresponsive?)")
        if p.returncode != 0:
            raise RuntimeError(f"sandbox setup failed: {p.stderr.strip() or p.stdout.strip()}")
        return p.stdout
