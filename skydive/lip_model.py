"""Opt-in local model installation and bounded in-memory inference for mouth crops."""
import argparse
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

MODEL_PATH = Path.home() / ".local/share/skydive-agent/models/olkavs/multiview_lip.pt"
MODEL_BYTES = 304202492
MODEL_SHA256 = "f41d742380af11b72f9cafe178cd59d0a9016c02f5a976145f5f7595d44326a5"
PATCH_BYTES = 224 * 224 * 3
MAX_FRAMES = 248


def available():
    try:
        info = MODEL_PATH.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_size == MODEL_BYTES
                and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and find_spec("torch") is not None)
    except OSError:
        return False


def install(source):
    """Install only a user-provided copy of the known checkpoint. No network."""
    if source.is_symlink() or not source.is_file() or source.stat().st_size != MODEL_BYTES:
        raise ValueError("unexpected_model_file")
    root = MODEL_PATH.parent
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe_model_directory")
    if os.path.lexists(MODEL_PATH):
        if available() and hashlib.sha256(MODEL_PATH.read_bytes()).hexdigest() == MODEL_SHA256:
            return
        raise ValueError("model_path_occupied")
    digest = hashlib.sha256()
    with source.open("rb") as src, tempfile.NamedTemporaryFile(dir=root) as tmp:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            digest.update(chunk)
            tmp.write(chunk)
        tmp.flush()
        if tmp.tell() != MODEL_BYTES or digest.hexdigest() != MODEL_SHA256:
            raise ValueError("model_not_confirmed")
        os.link(tmp.name, MODEL_PATH)


def _decode(stream=False):
    # The worker is deliberately short-lived. No files, tokens or network
    # endpoints are taken from the camera, the vocabulary, or the agent.
    if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import numpy as np
    from threading import Event
    from skydive.korean_vsr import load_reader, predict
    stopped = Event()
    source = sys.stdin.buffer
    try:
        reader = None
        if stream:
            reader = load_reader(stopped)
            print('{"ready":true}', flush=True)
        while True:
            preview = False
            if stream:
                header = source.readline(16)
                if not header:
                    return 0
                if (header[:2] not in (b"P ", b"F ") or not header.endswith(b"\n")
                        or not header[2:-1].isdigit()):
                    return 2
                preview = header.startswith(b"P")
                count = int(header[2:-1])
                if not 8 <= count <= MAX_FRAMES:
                    return 2
                raw = source.read(count * PATCH_BYTES)
                if len(raw) != count * PATCH_BYTES:
                    return 2
            else:
                raw = source.read(PATCH_BYTES * MAX_FRAMES + 1)
            if len(raw) % PATCH_BYTES or not 8 <= len(raw) // PATCH_BYTES <= MAX_FRAMES:
                return 2
            rgb = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 224, 224, 3)
            items = predict(rgb, 30., stopped, reader=reader, preview=preview)
            del rgb, raw
            print(json.dumps({"items": items}, ensure_ascii=True), flush=True)
            if not stream:
                return 0
    except (ValueError, RuntimeError, ImportError, OSError):
        print(json.dumps({"error": "model_unavailable"}))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] in (["--decode"], ["--stream"]):
        raise SystemExit(_decode(stream=sys.argv[1] == "--stream"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, required=True)
    try:
        install(parser.parse_args().install)
    except (OSError, ValueError) as failure:
        raise SystemExit(str(failure)) from None
    print("한국어 입모양 모델을 확인했습니다.")
