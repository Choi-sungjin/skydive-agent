"""Local-only cleanup of explicitly selected Skydive result folders."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from time import sleep

from .ipc import _unique_object


HOST = Path(__file__).resolve().parents[1] / ".build/close-results"
_APPS = ("editor", "preview", "finder")
_COUNTS = ("found", "eligible", "requested", "edited", "protected")
_FOLDER = re.compile(r"[0-9a-f]{16}")


def _missions():
    return Path.home() / ".local/share/skydive-agent/missions"


def _owned(path):
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077 and path.resolve() == path)


def _scan(action, folders):
    result = subprocess.run([str(HOST), action, *folders], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15,
                            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})
    if result.returncode:
        raise OSError
    raw = json.loads(result.stdout, object_pairs_hook=_unique_object)
    if type(raw) is not dict or set(raw) != set(_APPS):
        raise ValueError
    for row in raw.values():
        if (type(row) is not dict or row.keys() - set(_COUNTS)
                or any(type(n) is not int or n < 0 for n in row.values())
                or row.get("requested", 0) > row.get("eligible", 0)
                or sum(row.get(k, 0) for k in ("eligible", "edited", "protected")) > row.get("found", 0)):
            raise ValueError
    return {k: sum(row.get(k, 0) for row in raw.values()) for k in _COUNTS}


def close_results(folders):
    """Request closing matching unedited windows once. Verify with read-only follow-up scans."""
    report = dict(ok=False, found=0, requested=0, closed=0, remaining=None, edited=0, protected=0)
    # Never forward the helper's global selector, option names or caller-supplied paths.
    if type(folders) not in (list, tuple, set, frozenset):
        return dict(report, error="invalid_result_scope")
    selected = tuple(folders)
    if not 1 <= len(selected) <= 128 or not all(type(name) is str and _FOLDER.fullmatch(name) for name in selected):
        return dict(report, error="invalid_result_scope")
    names = sorted(set(selected))
    try:
        root = _missions()
        if not _owned(root) or not all(_owned(root / name) for name in names):
            raise OSError
    except (OSError, RuntimeError):
        return dict(report, error="unsafe_result_folder")
    if not HOST.is_file():
        return dict(report, error="build_native_first")
    try:
        before = _scan("--close", names)
        report.update(found=before["found"], requested=before["requested"])
        # An AX press confirms a request, not that the window has disappeared.
        for delay in (0, .15, .35, .55):
            if delay:
                sleep(delay)
            after = _scan("--list", names)
            if not after["eligible"] or not before["requested"]:
                break
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return dict(report, error="cleanup_unavailable")
    removed = max(0, before["found"] - after["found"])
    report.update(closed=min(removed, before["requested"]), remaining=after["found"],
                  edited=after["edited"], protected=after["found"] - after["eligible"] - after["edited"])
    if report["remaining"]:
        return dict(report, error="protected_results" if not after["eligible"] else "results_still_open")
    return dict(report, ok=True)


@contextmanager
def cleanup_test_results():
    """Opt-in test fixture. Observe new workspaces in this process, including its GUI worker."""
    from unittest.mock import patch
    from .artifacts import Workspace

    owner = os.getpid()
    original = Workspace.__init__
    created = []
    report = {}

    def track(workspace, *args, **kwargs):
        original(workspace, *args, **kwargs)
        folder = workspace.directory
        if os.getpid() == owner and folder.parent == _missions() and _FOLDER.fullmatch(folder.name):
            created.append(folder.name)

    try:
        with patch.object(Workspace, "__init__", track):
            yield report
    finally:
        if created and os.getpid() == owner:
            report.update(close_results(created))
        else:
            report.update(ok=True, found=0, requested=0, closed=0, remaining=0, edited=0, protected=0)
