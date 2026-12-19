"""Create and revisit only the private documents belonging to this mission."""
import base64
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess

HOST = Path(__file__).resolve().parents[1] / ".build/artifact-host"
APPS = {"note": "editor", "pdf": "preview"}
MAX_TEXT = 12_000


def _native(op, **fields):
    if not HOST.is_file():
        return {"ok": False, "error": "build_native_first"}
    try:
        proc = subprocess.run([str(HOST)], input=json.dumps(dict(op=op, **fields)).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                              env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"})
        result = json.loads(proc.stdout)
        if not proc.returncode and isinstance(result, dict) and type(result.get("ok")) is bool:
            return result
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {"ok": False, "error": "artifact_host_unavailable"}


def _private(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _valid(text):
    return (type(text) is str and 0 < len(text) <= MAX_TEXT and text.strip()
            and all(c.isprintable() or c in "\n\r\t\u00a0\u200d\u3000" for c in text))


class Workspace:
    def __init__(self, root=None):
        root = Path(root) if root else Path.home() / ".local/share/skydive-agent/missions"
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not _private(root) or root.resolve() != root.absolute():
            raise OSError("unsafe_mission_directory")
        self.directory = root / secrets.token_hex(8)
        self.directory.mkdir(mode=0o700)
        self._records = {}
        self.before_write = None

    @property
    def files(self):
        return {kind: record[0] for kind, record in self._records.items()}

    def original_text(self, kind):
        # The caller checks that the document still matches this record. Never
        # reopen a path for a second read after ownership was verified.
        if kind not in self._records:
            raise ValueError("artifact_missing")
        return self._records[kind][3]

    def write_note(self, text):
        return self._create("note", text)

    def page_count(self, text):
        if not _valid(text):
            return None
        result = _native("render", text=text)
        return result.get("pages") if result.get("ok") else None

    def make_pdf(self, text):
        return self._create("pdf", text)

    def _create(self, kind, text):
        app = APPS[kind]
        if not _valid(text):
            return dict(ok=False, app=app, error="invalid_document_text")
        if kind == "pdf":
            rendered = _native("render", text=text)
            if not rendered["ok"]:
                return dict(rendered, app=app)
            try:
                data = base64.b64decode(rendered["pdf"], validate=True)
                if not data.startswith(b"%PDF-"):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                return dict(ok=False, app=app, error="pdf_render_failed")
        else:
            data = text.encode("utf-8")
        if self.before_write:
            self.before_write()
        suffix = "pdf" if kind == "pdf" else "txt"
        path = self.directory / f"Skydive-{secrets.token_hex(4)}.{suffix}"
        try:
            if not self._safe():
                raise OSError
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                info = os.fstat(stream.fileno())
        except OSError:
            return dict(ok=False, app=app, error="artifact_write_failed")
        self._records[kind] = path, info, data, text
        return self.focus(kind)

    def _safe(self):
        return (self.directory.resolve() == self.directory.absolute()
                and _private(self.directory.parent) and _private(self.directory))

    def _operate(self, kind, op):
        if type(kind) is not str or kind not in APPS:
            return dict(ok=False, error="invalid_artifact_kind")
        app = "finder" if op == "reveal" else APPS[kind]
        if kind not in self._records:
            return dict(ok=False, app=app, error="artifact_missing")
        path, info, data, text = self._records[kind]
        try:
            if not self._safe():
                raise OSError
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                now = os.fstat(fd)
                if (not os.path.samestat(info, now) or not stat.S_ISREG(now.st_mode)
                        or now.st_nlink != 1 or now.st_mode & 0o077 or now.st_uid != os.getuid()
                        or stream.read(len(data) + 1) != data):
                    raise OSError
        except OSError:
            return dict(ok=False, app=app, file=path.name, error="artifact_changed")
        reply = _native(op, folder=self.directory.name, file=path.name, text=text)
        return dict(reply, app=app, file=path.name, characters=len(text))

    def focus(self, kind):
        return self._operate(kind, "focus")

    def verify(self, kind):
        return self._operate(kind, "verify")

    def reveal(self, kind):
        return self._operate(kind, "reveal")
