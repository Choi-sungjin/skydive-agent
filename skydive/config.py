"""Print client settings or add a local Atlas stdio entry, without touching credentials."""
import json
import os
from pathlib import Path
import stat
import tempfile


def settings():
    return {"command": str(Path(__file__).resolve().parents[1] / "run-agent"), "args": ["mcp"]}


def register_atlas():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "atlas-map"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "mcp-servers.json"
    entries = []
    original = None
    if path.is_symlink():
        raise ValueError("unsafe settings file")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("unsafe settings file")
        original = path.read_bytes()
        entries = json.loads(original)
    if not isinstance(entries, list) or not all(isinstance(row, dict) for row in entries):
        raise ValueError("invalid settings")
    server = dict(id="skydive-agent-local", name="Skydive Agent", enabled=True, kind="stdio", url="", **settings())
    for row in entries:
        if row.get("command") == server["command"] and row.get("args") == server["args"]:
            return dict(ok=True, status="already_registered", enabled=row.get("enabled", False))
        if row.get("id") == server["id"] or row.get("name") == server["name"]:
            return dict(ok=False, error="atlas_entry_conflict")
    entries.append(server)
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
        tmp = Path(out.name)
        out.write((json.dumps(entries, indent=2, ensure_ascii=False) + "\n").encode())
    try:
        if original is None:
            os.link(tmp, path)  # Never overwrite a concurrently created configuration.
        elif path.read_bytes() == original and not path.is_symlink():
            os.replace(tmp, path)
        else:
            return dict(ok=False, error="atlas_config_changed")
    finally:
        tmp.unlink(missing_ok=True)
    return dict(ok=True, status="registered", enabled=True)
