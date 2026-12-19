"""Prompt-only ACP with exact model and thinking-level readback for direct video."""
import base64
import json
import os
from queue import Empty, Queue
import signal
import subprocess
import sys
from threading import Thread
from time import monotonic

HELIUM = "gemini-helium-xhigh"
NEON = "gemini-4-neon-high"
VIDEO_MODELS = {HELIUM: ("gemini-helium", "xhigh"), NEON: ("gemini-4-neon", "high")}


class Session:
    """One private conversation per job. No filesystem or terminal operations granted."""

    def __init__(self, profile, cwd, env=None, model=None, stopped=None):
        self.seq = 0
        self.stopped = stopped
        self.cwd = str(cwd)
        self.frames = Queue()
        self.settings = {}
        self.model = model
        self.turns = 0
        self.sid = None
        self._check_cancelled()
        if model is not None and model not in VIDEO_MODELS:
            raise ValueError("model_unavailable")
        args = ["agy", "acp", "--gemini-dir", str(profile), "--app-data-dir", "atlas",
                "--sandbox", "--include-default-customizations=false"]
        self.child = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=self.cwd, env=env, text=True, start_new_session=stopped is not None)
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            hello = self.rpc("initialize", protocolVersion=1, clientCapabilities={})
            caps = hello.get("agentCapabilities", {}).get("promptCapabilities", {})
            self.embedded = caps.get("embeddedContext") is True
            initial = self.rpc("session/new", cwd=self.cwd, mcpServers=[])
            if (not isinstance(initial, dict) or not isinstance(initial.get("sessionId"), str)
                    or not initial["sessionId"]):
                raise ValueError("acp_error")
            self.sid = initial["sessionId"]
            self._options(initial)
            if model:
                models = initial.get("models")
                offered = models.get("availableModels") if isinstance(models, dict) else None
                if not isinstance(offered, list) or not any(
                        isinstance(m, dict) and m.get("modelId") == model for m in offered):
                    raise ValueError("model_unavailable")
                self.rpc("session/set_model", sessionId=self.sid, modelId=model)
                report = self.rpc("session/set_config_option", sessionId=self.sid,
                                  configId="thought_level", value=VIDEO_MODELS[model][1])
                # Initial defaults or intermediate updates cannot confirm a
                # selection. Both values must be present in this response.
                self.settings.clear()
                self._options(report)
                self._verify()
        except BaseException:
            self.close()
            raise

    def _options(self, data):
        options = data.get("configOptions", []) if isinstance(data, dict) else None
        if not isinstance(options, list):
            raise ValueError("model_not_confirmed")
        current = {}
        for item in options:
            if not isinstance(item, dict):
                raise ValueError("model_not_confirmed")
            if item.get("id") in ("model", "thought_level"):
                if item["id"] in current:
                    raise ValueError("model_not_confirmed")
                current[item["id"]] = item.get("currentValue")
        self.settings.update(current)

    def _verify(self):
        if self.model:
            actual = (self.settings.get("model"), self.settings.get("thought_level"))
            if actual != VIDEO_MODELS.get(self.model):
                raise ValueError("model_not_confirmed")

    def _read(self):
        try:
            for line in self.child.stdout:
                self.frames.put(json.loads(line))
        except (OSError, ValueError):
            pass
        finally:
            self.frames.put(None)

    def send(self, **fields):
        print(json.dumps({"jsonrpc": "2.0", **fields}), file=self.child.stdin, flush=True)

    def _check_cancelled(self):
        if self.stopped is not None and self.stopped.is_set():
            raise ValueError("cancelled")

    def rpc(self, verb, **inputs):
        self._check_cancelled()
        self.seq += 1
        self.send(id=self.seq, method=verb, params=inputs)
        deadline = monotonic() + 90
        while monotonic() < deadline:
            self._check_cancelled()
            try:
                msg = self.frames.get(timeout=.15)
            except Empty:
                continue
            self._check_cancelled()
            if msg is None:
                raise ValueError("acp_closed")
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise ValueError("acp_error")
            if "method" in msg:
                if "id" in msg:
                    self.send(id=msg["id"], error={"code": -32601, "message": "Unavailable"})
                    continue
                params = msg.get("params")
                if (msg["method"] != "session/update" or self.sid is None
                        or not isinstance(params, dict) or params.get("sessionId") != self.sid):
                    continue
                change = params.get("update", {})
                self._options(change)
                if verb == "session/prompt":
                    self._verify()
                    if change.get("sessionUpdate") == "agent_message_chunk":
                        content = change.get("content")
                        if (isinstance(content, dict) and content.get("type") == "text"
                                and isinstance(content.get("text"), str)):
                            self.parts.append(content["text"])
                if change.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                    raise ValueError("unexpected_provider_tool")
            elif type(msg.get("id")) is int and msg["id"] == self.seq:
                if "error" in msg:
                    detail = str(msg["error"]).lower()
                    raise ValueError("quota" if "quota" in detail else "auth" if "auth" in detail else "acp_error")
                if "result" not in msg:
                    raise ValueError("acp_error")
                return msg["result"]
        raise ValueError("provider_timeout")

    def ask(self, prompt, *, video=None):
        self._verify()
        self.parts = []
        blocks = [{"type": "text", "text": prompt}]
        if video is not None:
            if not self.embedded or self.model not in VIDEO_MODELS:
                raise ValueError("video_transport_unavailable")
            if (type(video) is not bytes or len(video) > 2_000_000 or video[4:8] != b"ftyp"
                    or b"mdat" not in video):
                raise ValueError("invalid_video")
            blocks.append({"type": "resource", "resource": {
                "uri": f"memory:///window-{self.turns + 1}.mp4", "mimeType": "video/mp4",
                "blob": base64.b64encode(video).decode("ascii"),
            }})
        result = self.rpc("session/prompt", sessionId=self.sid, prompt=blocks)
        self._verify()
        text = "".join(self.parts).strip()
        if not isinstance(result, dict) or result.get("stopReason") != "end_turn" or not text:
            raise ValueError("incomplete")
        self.turns += 1
        return text

    def close(self):
        if self.child.poll() is None:
            if self.stopped is not None:
                try:
                    os.killpg(self.child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                self.child.terminate()
            try:
                self.child.wait(3)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.reader.join(timeout=1)
        self.child.stdin.close()
        self.child.stdout.close()


def main():
    prompt = sys.stdin.read()
    args = sys.argv[1:]
    session = Session(args[0], os.getcwd(), model=args[1] if len(args) > 1 else None)
    try:
        print(session.ask(prompt))
    finally:
        session.close()


if __name__ == "__main__":
    main()
