"""Optional loopback Muse runtime. Own only a child started by this application."""
import atexit
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
from threading import Event, Lock
from time import monotonic, sleep

from .ipc import _unique_object


BINARY = Path(__file__).resolve().parents[1] / ".build/muse-ollama/ollama"
DEFAULT, ISOLATED = 11434, 11443
_START_TIMEOUT = 65
_lock = Lock()
_closing = Event()
_owned = None
_origin = None


def _port():
    value = os.environ.get("SKYDIVE_MUSE_PORT")
    if value is None:
        path = Path.home() / ".config/skydive-agent/muse-port"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                attrs = os.fstat(fd)
                if (not stat.S_ISREG(attrs.st_mode) or attrs.st_uid != os.getuid()
                        or attrs.st_mode & 0o022 or attrs.st_size > 16):
                    raise ValueError("invalid_ollama_port")
                value = stream.read(17).decode("ascii").strip()
        except FileNotFoundError:
            return DEFAULT
        except (OSError, UnicodeError):
            raise ValueError("invalid_ollama_port") from None
    if value not in ("11434", "11443"):
        raise ValueError("invalid_ollama_port")
    return int(value)


def _ready():
    # Only a refused TCP connection means it is safe to attempt a launch.
    # A slow, malformed or unrelated service is never stopped or replaced.
    conn = HTTPConnection("127.0.0.1", ISOLATED, timeout=.5)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return False
        conn.request("GET", "/api/version", headers={"Connection": "close"})
        reply = conn.getresponse()
        raw = reply.read(513)
        if reply.status != 200 or len(raw) > 512:
            raise ValueError
        info = json.loads(raw, object_pairs_hook=_unique_object)
        version = info.get("version") if isinstance(info, dict) else None
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?", version):
            raise ValueError
        return True
    except (HTTPException, OSError, ValueError, RecursionError):
        raise ValueError("ollama_unavailable") from None
    finally:
        conn.close()


def _launch():
    try:
        if not BINARY.is_file() or BINARY.resolve() != BINARY or not os.access(BINARY, os.X_OK):
            raise ValueError("ollama_unavailable")
        env = dict(HOME=str(Path.home()), PATH="/usr/bin:/bin",
                   OLLAMA_HOST="127.0.0.1:11443", OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1",
                   OLLAMA_NUM_PARALLEL="1", OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_CONTEXT_LENGTH="8192",
                   # Keep the active MLX prefix in memory, not private window
                   # embeddings on disk. Only our isolated child sees this policy.
                   OLLAMA_KV_CACHE_POLICY="lean", OLLAMA_KV_CACHE_DISK_SIZE="0")
        return subprocess.Popen([str(BINARY), "serve"], cwd=BINARY.parent, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("ollama_unavailable") from None


def _signal_group(child, sig):
    # start_new_session=True fixes the original SID and PGID to the child PID.
    # Never redirect the signal to a group obtained from the OS.
    pgid = child.pid
    if type(pgid) is not int or pgid <= 1 or pgid == os.getpgrp():
        return False
    try:
        try:
            if os.getpgid(pgid) != pgid or os.getsid(pgid) != pgid or child.returncode is not None:
                return False
        except ProcessLookupError:
            # The server may have exited first. Its runner still belongs to
            # the original group, even if it was reparented to launchd.
            pass
        os.killpg(pgid, sig)
        return True
    except OSError:
        return False


def _release():
    global _owned, _origin
    child, origin = _owned, _origin
    _owned = _origin = None
    if child is None or origin != (os.getpid(), child.pid):
        return
    # Don't poll/wait on the leader between signals: keeping the child
    # unreaped reserves its PID while we give the entire group time to exit.
    if _signal_group(child, signal.SIGTERM):
        for _ in range(10):
            if not _signal_group(child, 0):
                break
            sleep(.05)
        else:
            _signal_group(child, signal.SIGKILL)
    try:
        child.wait(timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _exited():
    if _owned is not None and _owned.poll() is not None:
        # Retire the original group immediately after the first observed exit.
        _release()
        return True
    return False


def _check(stopped, deadline):
    if _closing.is_set() or stopped is not None and stopped.is_set():
        raise ValueError("cancelled")
    if monotonic() >= deadline:
        raise ValueError("provider_timeout")


def ensure(stopped=None) -> int:
    """Return the selected port. The standard server is never probed or launched."""
    global _owned, _origin
    if _port() == DEFAULT:
        return DEFAULT
    deadline = monotonic() + _START_TIMEOUT
    while not _lock.acquire(timeout=.1):
        _check(stopped, deadline)
    started = False
    try:
        _check(stopped, deadline)
        _exited()
        while True:
            try:
                ready = _ready()
            except ValueError:
                if not started or _owned is None or _exited():
                    raise
                ready = False
            _check(stopped, deadline)
            if ready:
                return ISOLATED
            if _owned is None:
                _owned = _launch()
                _origin = (os.getpid(), _owned.pid)
                started = True
            elif _exited():
                raise ValueError("ollama_unavailable")
            _closing.wait(.1)
            _check(stopped, deadline)
    except Exception:
        if started:
            _release()
        raise
    finally:
        _lock.release()


def shutdown():
    """Stop only the private group we spawned, never a discovered service."""
    _closing.set()
    try:
        with _lock:
            _release()
    finally:
        _closing.clear()


atexit.register(shutdown)
