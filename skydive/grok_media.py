"""Grok CLI visual transport. Ordered ACP image blocks from a live RGB clip."""
import base64
import errno
from io import BytesIO
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from .drivers import command, _model_id
from .ipc import _unique_object


MODEL = "grok-4.6"


def _inputs(prompt, frames, fps, stopped=None):
    import numpy as np
    from PIL import Image
    if (getattr(frames, "ndim", 0) != 4 or frames.shape[3] != 3 or str(frames.dtype) != "uint8"
            or not 2 <= len(frames) <= 18 or not all(0 < n <= 2048 for n in frames.shape[1:3])
            or type(fps) not in (int, float) or not 0 < fps <= 12):
        raise ValueError("invalid_frames")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 64000:
        raise ValueError("invalid_prompt")
    # Grok interprets @path in prompts as local file references even with tools disabled.
    prompt = re.sub(r"(?<!\w)@", r"\\u0040", prompt)
    text = prompt + f"\nLive video: {len(frames)} RGB frames in chronological order at {fps:g} fps."
    parts = [dict(type="text", text=text)]
    for index, frame in enumerate(frames):
        if stopped is not None and stopped.is_set():
            raise ValueError("cancelled")
        if index == 0 or not np.array_equal(frame, frames[index - 1]):
            with BytesIO() as buf:
                Image.fromarray(frame).save(buf, format="JPEG", quality=87)
                data = base64.b64encode(buf.getbuffer()).decode("ascii")
        parts.append(dict(type="image", mimeType="image/jpeg", data=data))
    return parts


def _check(stopped, deadline):
    if stopped.is_set():
        raise ValueError("cancelled")
    if monotonic() >= deadline:
        raise ValueError("provider_timeout")


def _send(proc, pipe, payload, stopped, deadline):
    # A .json FIFO selects the CLI's ACP block parser without putting the content
    # in argv or a regular file. Never block waiting for a reader that failed.
    while True:
        _check(stopped, deadline)
        if proc.poll() is not None:
            return False
        try:
            fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            break
        except OSError as exc:
            if exc.errno != errno.ENXIO:
                raise
            stopped.wait(.01)
    try:
        # A busy reader usually drains a pipe in microseconds. A fixed sleep
        # per short write adds seconds to a large sequence on macOS.
        with selectors.DefaultSelector() as ready:
            ready.register(fd, selectors.EVENT_WRITE)
            pending = memoryview(payload)
            while pending:
                _check(stopped, deadline)
                try:
                    count = os.write(fd, pending)
                    if not count:
                        return False
                    pending = pending[count:]
                except BlockingIOError:
                    ready.select(.025)
                except BrokenPipeError:
                    return False
    finally:
        os.close(fd)
    return True


def _reply(out):
    try:
        info = json.loads(out, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError("invalid_response") from None
    if not isinstance(info, dict) or info.get("is_error"):
        raise ValueError("provider_failed")
    if info.get("permission_denials") or info.get("toolCalls") or info.get("tool_calls"):
        raise ValueError("unexpected_provider_tool")
    text = info.get("text", info.get("result"))
    if (not isinstance(text, str) or not text.strip()
            or info.get("stopReason", info.get("stop_reason")) != "end_turn"):
        raise ValueError("incomplete")
    usage = info.get("modelUsage")
    if (not isinstance(usage, dict) or len(usage) != 1 or _model_id(next(iter(usage))) != MODEL
            or info.get("model", MODEL) != MODEL):
        raise ValueError("model_not_confirmed")
    return text.strip(), MODEL


def ask(prompt, frames, fps, stopped, *, initial=False):
    """One subscription call. No alternate provider, web search, tool or text fallback."""
    deadline = monotonic() + 95
    _check(stopped, deadline)
    args, env = command("grok")
    if args[-1] != "-p" or "XAI_API_KEY" in env:
        raise ValueError("invalid_grok_configuration")
    # Avoid diagnostic file output and alternate API-key routing.
    for key in ("GROK_LOG_FILE", "RUST_LOG", "GROK_API_KEY", "GROK_AUTH_PROVIDER_COMMAND"):
        env.pop(key, None)
    if initial and frames is None:
        parts = [dict(type="text", text=re.sub(r"(?<!\w)@", r"\\u0040", prompt))]
    else:
        parts = _inputs(prompt, frames, fps, stopped)
    payload = json.dumps(parts, separators=(",", ":"), ensure_ascii=False).encode()
    del parts
    _check(stopped, deadline)
    with TemporaryDirectory() as work:
        pipe = Path(work) / "frames.json"
        os.mkfifo(pipe, 0o600)
        argv = [*args[:-1], "--model", MODEL, "--max-turns", "1", "--prompt-file", str(pipe)]
        with subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True) as proc:
            try:
                sent = _send(proc, pipe, payload, stopped, deadline)
                if sent and hasattr(stopped, "media_sent"):
                    stopped.media_sent()
                del payload
                while True:
                    _check(stopped, deadline)
                    try:
                        out, diag = proc.communicate(timeout=.035)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                _check(stopped, deadline)
                if not sent or proc.returncode or not out.strip():
                    hint = (diag + out).lower()
                    if any(s in hint for s in (b"quota", b"rate limit", b"usage limit", b"credits")):
                        raise ValueError("usage_limit")
                    if any(s in hint for s in (b"auth", b"login", b"sign in")):
                        raise ValueError("login_required")
                    raise ValueError("grok_media_failed")
                reply = _reply(out)
                _check(stopped, deadline)
                return reply
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(.15)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()
