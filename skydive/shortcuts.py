"""Global shortcut presets. The helper registers only the two advertised chords."""
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile

PRESETS = {"default": "⌃⇧", "alternate": "⌃⌥⇧", "off": ""}


def _path(*, create=False):
    root = Path.home() / ".config" / "skydive-agent"
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise OSError("unsafe settings directory")
    path = root / "hotkeys"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or info.st_mode & 0o022 or info.st_size > 32):
        raise OSError("unsafe shortcut preference")
    return path


def load():
    try:
        value = _path().read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return "default"
    except (OSError, UnicodeError):
        return "off"
    return value if value in PRESETS else "off"


def save(preset):
    if type(preset) is not str or preset not in PRESETS:
        return False
    try:
        path = _path(create=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            name = Path(tmp.name)
            try:
                tmp.write((preset + "\n").encode("ascii"))
                tmp.flush()
                os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def hint(preset, summon, stop):
    keys = PRESETS[preset]
    if not keys:
        return "전역 단축키 끔  ·  메뉴에서 열기  ·  중지 Esc"
    opening = "명령 " + keys + "Space" if summon else "명령 키 사용 불가 · 메뉴에서 열기"
    stopping = "중지 " + keys + "F12" if stop else "전역 중지 키 사용 불가 · 입력창에서 Esc"
    return opening + "  ·  " + stopping
