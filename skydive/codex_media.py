"""Codex app-server visual input, in-memory on stdio. No temporary media files."""
import base64
from collections import deque
from contextlib import suppress
import io
import json
import os
from queue import Empty, Queue
import re
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from .drivers import command, _model_id
from .ipc import _unique_object


def _inputs(prompt, frames, fps):
    from PIL import Image
    if (getattr(frames, "ndim", 0) != 4 or frames.shape[3] != 3 or str(frames.dtype) != "uint8"
            or not 2 <= len(frames) <= 18 or not all(0 < n <= 2048 for n in frames.shape[1:3])
            or type(fps) not in (int, float) or not 0 < fps <= 12):
        raise ValueError("invalid_frames")
    if type(prompt) is not str or not prompt.strip() or len(prompt) > 64000:
        raise ValueError("invalid_prompt")
    parts = [dict(type="text", text=prompt + f"\nLive video: {len(frames)} RGB frames in order at {fps:g} fps.")]
    for frame in frames:
        data = io.BytesIO()
        Image.fromarray(frame).save(data, format="JPEG", quality=87)
        parts.append(dict(type="image", url="data:image/jpeg;base64," +
                          base64.b64encode(data.getvalue()).decode("ascii")))
    return parts


def _check_item(item):
    if not isinstance(item, dict) or item.get("type") not in (
            "userMessage", "agentMessage", "reasoning", "plan", "contextCompaction"):
        raise ValueError("unexpected_provider_tool")


def _turn(data):
    turn = data.get("turn")
    if (not isinstance(turn, dict) or not isinstance(turn.get("id"), str) or not turn["id"]
            or not isinstance(turn.get("items", []), list)):
        raise ValueError("codex_turn_failed")
    for item in turn.get("items", []):
        _check_item(item)
    return turn


def ask(prompt, frames, fps, stopped):
    """Submit one prompt to a disposable ChatGPT thread and accept its final answer only."""
    if stopped.is_set():
        raise ValueError("cancelled")
    blocks = [dict(type="text", text=prompt)] if frames is None else _inputs(prompt, frames, fps)
    args = ["codex", "app-server", "--listen", "stdio://", "-c", "project_doc_max_bytes=0",
            "-c", "features.shell_tool=false", "-c", 'web_search="disabled"',
            "-c", "mcp_servers={}"]
    _, env = command("codex")
    for key in ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        env.pop(key, None)
    with TemporaryDirectory() as temp:
        proc = subprocess.Popen(args, cwd=temp, env=env, stdout=subprocess.PIPE, stdin=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        events = Queue()
        pending = deque()
        deadline = monotonic() + 95

        def read():
            try:
                for line in proc.stdout:
                    events.put(json.loads(line, object_pairs_hook=_unique_object))
            except (ValueError, OSError, RecursionError):
                pass
            finally:
                events.put(None)

        def send(**packet):
            if stopped.is_set():
                raise ValueError("cancelled")
            proc.stdin.write(json.dumps(packet, separators=(",", ":")).encode() + b"\n")
            proc.stdin.flush()

        def receive():
            while monotonic() < deadline:
                if stopped.is_set():
                    raise ValueError("cancelled")
                try:
                    msg = events.get(timeout=.15)
                except Empty:
                    continue
                if stopped.is_set():
                    raise ValueError("cancelled")
                if not isinstance(msg, dict) or not isinstance(msg.get("params", {}), dict):
                    raise ValueError("codex_unavailable")
                if "method" in msg and "id" in msg:
                    send(id=msg["id"], error={"code": -32601, "message": "Operation not available"})
                    raise ValueError("unexpected_provider_tool")
                if msg.get("method") == "account/updated" and msg.get("params", {}).get("authMode") != "chatgpt":
                    raise ValueError("subscription_login_required")
                return msg
            raise ValueError("provider_timeout")

        def request(i, method, params):
            send(id=i, method=method, params=params)
            while True:
                event = receive()
                if type(event.get("id")) is int and event["id"] == i:
                    if "error" in event or not isinstance(event.get("result"), dict):
                        raise ValueError("codex_" + method.split("/")[0] + "_failed")
                    return event["result"]
                if method == "turn/start" and "method" in event:
                    # Some servers begin sending item events before acknowledging the turn.
                    pending.append(event)

        worker = Thread(target=read, daemon=True)
        worker.start()
        try:
            request(1, "initialize", dict(clientInfo={"name": "skydive_agent", "version": "1.0.0"},
                                          capabilities={"experimentalApi": True}))
            send(method="initialized")
            account = request(2, "account/read", {"refreshToken": False}).get("account")
            if not isinstance(account, dict) or account.get("type") != "chatgpt":
                raise ValueError("subscription_login_required")
            del account
            thread = request(3, "thread/start", dict(
                cwd=temp, ephemeral=True, sandbox="read-only", approvalPolicy="never",
                dynamicTools=[], selectedCapabilityRoots=[], allowProviderModelFallback=False,
                baseInstructions="You are a visual planner only. Never use tools or access files. Respond only to the current user prompt.",
                config={"project_doc_max_bytes": 0, "web_search": "disabled"}))
            info = thread.get("thread")
            sandbox = thread.get("sandbox")
            if (not isinstance(info, dict) or not isinstance(info.get("id"), str) or not info["id"]
                    or info.get("ephemeral") is not True or thread.get("approvalPolicy") != "never"
                    or not isinstance(sandbox, dict) or sandbox.get("type") != "readOnly"
                    or sandbox.get("networkAccess")):
                raise ValueError("codex_unsafe_thread")
            tid = info["id"]
            model = _model_id(thread.get("model"))
            if thread.get("modelProvider") != "openai" or not re.match(r"^(gpt-|codex-|o[1-9])", model):
                raise ValueError("model_not_confirmed")
            started = _turn(request(4, "turn/start", dict(threadId=tid, model=model, input=blocks)))
            text = ""
            while True:
                event = pending.popleft() if pending else receive()
                params = event.get("params", {})
                if params.get("threadId") != tid:
                    continue
                method = event.get("method")
                if method == "model/rerouted":
                    raise ValueError("model_not_confirmed")
                if method in ("item/started", "item/completed") and params.get("turnId") == started["id"]:
                    item = params.get("item")
                    _check_item(item)
                    if (method == "item/completed" and item["type"] == "agentMessage"
                            and item.get("phase") in (None, "final_answer")):
                        text = item.get("text")
                if method == "turn/completed":
                    turn = _turn(params)
                    if turn["id"] != started["id"]:
                        continue
                    if (turn.get("status") != "completed" or turn.get("error") is not None
                            or not isinstance(text, str) or not text.strip()):
                        raise ValueError("codex_turn_incomplete")
                    if stopped.is_set():
                        raise ValueError("cancelled")
                    return text.strip(), model
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            worker.join(timeout=1)
            with suppress(OSError):
                proc.stdin.close()
            with suppress(OSError):
                proc.stdout.close()
