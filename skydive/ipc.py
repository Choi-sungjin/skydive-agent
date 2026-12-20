"""One JSON request per connection to the current user's local review desk."""
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
from threading import Event, Thread

LIMIT = 32768
REPLY_LIMIT = 512 * 1024


def directory():
    base = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not base.is_absolute():
        base = Path.home() / ".cache"
    path = base / "skydive-agent"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("unsafe runtime directory")
    return path


def exclusive_lock(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise OSError("unsafe lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_socket(path):
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise OSError("unsafe socket")


def encode(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate field")
    return value


def read(sock, limit):
    with sock.makefile("rb") as stream:
        raw = stream.readline(limit + 1)
    if len(raw) > limit or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    if type(value) is not dict:
        raise ValueError("expected object")
    return value


def request(message):
    try:
        path = directory() / "desk.sock"
        check_socket(path)
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(path))
            client.sendall(encode(message))
            return read(client, REPLY_LIMIT)
    except (OSError, ValueError, RecursionError):
        return {"ok": False, "error": "desk_unavailable",
                "message": "같은 계정의 Skydive 검토 창을 열고 연결 상태를 확인하세요."}


class Server:
    """The handler owns request state. This thread never executes desktop actions."""

    def __init__(self, handler):
        self.handler = handler
        self.stop = Event()
        self.thread = None
        self.sock = None
        self.lock = None
        self.bound = False

    def start(self):
        root = directory()
        self.path = root / "desk.sock"
        self.lock = exclusive_lock(root / "desk.lock")
        try:
            try:
                check_socket(self.path)
            except FileNotFoundError:
                pass
            else:
                self.path.unlink()  # stale socket after a crash, under the exclusive lock
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.bind(str(self.path))
            self.bound = True
            self.path.chmod(0o600)
            self.sock.listen(64)
            self.sock.settimeout(.2)
            self.thread = Thread(target=self._listen, name="Skydive inbox", daemon=True)
            self.thread.start()
        except BaseException:
            self.close()
            raise
        return self

    def _listen(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(.5)
                try:
                    try:
                        reply = self.handler(read(conn, LIMIT))
                        packet = encode(reply)
                    except (ValueError, TypeError, RecursionError, KeyError):
                        packet = encode({"ok": False, "error": "invalid_request"})
                    conn.sendall(packet)
                except OSError:
                    pass

    def close(self):
        self.stop.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.5)
        if self.sock:
            self.sock.close()
        try:
            if self.bound:
                self.bound = False
                try:
                    check_socket(self.path)
                    self.path.unlink()
                except OSError:
                    pass
        finally:
            if self.lock is not None:
                os.close(self.lock)
                self.lock = None
