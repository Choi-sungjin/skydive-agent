"""Prompt-only ACP with exact model and thinking-level readback for direct video."""
import base64
from contextlib import suppress
import json
import os
from queue import Empty, Queue
import signal
import subprocess
import sys
from threading import Event, Thread
from time import monotonic

HELIUM = "gemini-helium-xhigh"
NEON = "gemini-4-neon-high"
VIDEO_MODELS = {HELIUM: ("gemini-helium", "xhigh"), NEON: ("gemini-4-neon", "high")}


class _Preparation:
    """A fresh connection only. The worker has no prompt, video or history."""

    def __init__(self, profile, cwd, env, model, stopped):
        self.stopped = stopped
        self.abort = Event()
        self.connection = None
        self.error = None
        self.worker = Thread(target=self._connect, args=(profile, cwd, env, model),
                             name="Skydive ACP preparation", daemon=True)
        self.worker.start()

    def is_set(self):
        return self.abort.is_set() or self.stopped.is_set()

    def _connect(self, profile, cwd, env, model):
        try:
            self.connection = Session(profile, cwd, env, model, self)
            if not self.connection.embedded:
                self.error = "video_transport_unavailable"
        except ValueError as exc:
            self.error = str(exc)
        except (OSError, RuntimeError, TypeError, AttributeError):
            self.error = "provider_unavailable"
        finally:
            if self.error or self.is_set():
                self._discard()

    def _discard(self):
        if self.connection is not None:
            self.connection._shutdown(fast=True)
            self.connection = None

    def close(self):
        self.abort.set()
        self.worker.join()
        self._discard()


class Session:
    """A single worker owns this session. Steering signals only set an event."""

    stopped = None
    needs_reset = False
    _interrupt = None
    _closed = False
    _preparation = None

    def __init__(self, profile, cwd, env=None, model=None, stopped=None):
        self.stopped = stopped
        self.cwd = str(cwd)
        self.model = model
        self.turns = 0
        self.child = None
        self._profile = str(profile)
        self._env = env
        if isinstance(stopped, _Preparation):
            # Use cancellable writes and the shorter wait interval throughout setup.
            self._interrupt = stopped.abort
        self._start()

    def prewarm_retry(self):
        """Overlap a planned retry's handshake with transcription. Never start a turn."""
        if (self._closed or not self.needs_reset or self.child is not None
                or self._preparation is not None or self._interrupt is not None
                or self.stopped is None or self.stopped.is_set() or self.model not in VIDEO_MODELS):
            return False
        self._preparation = _Preparation(self._profile, self.cwd, self._env, self.model, self.stopped)
        return True

    def _resume(self):
        prepared = self._preparation
        if prepared is None:
            self._start()
            return
        while prepared.worker.is_alive():
            self._check_cancelled()
            prepared.worker.join(timeout=.025)
        self._check_cancelled()
        fresh = prepared.connection
        if prepared.error or fresh is None or fresh.model != self.model:
            self.close()
            raise ValueError(prepared.error or "model_not_confirmed")
        try:
            fresh._check_idle()
        except ValueError:
            self.close()
            raise
        # Only transfer this connection's transport. Preserve the original stop
        # token, completed turn count and the new turn's interruption token.
        self.seq, self.sid, self.settings = fresh.seq, fresh.sid, fresh.settings
        self.embedded, self.frames, self.reader = fresh.embedded, fresh.frames, fresh.reader
        self.child, fresh.child = fresh.child, None
        self._writer = self._preparation = prepared.connection = None
        self.needs_reset = False

    def _check_idle(self):
        # Account for notifications that arrived while speech was still being
        # transcribed, before handing any user content to the new process.
        if self.child.poll() is not None:
            raise ValueError("acp_closed")
        for _ in range(256):
            try:
                msg = self.frames.get_nowait()
            except Empty:
                self._verify()
                return
            if msg is None:
                raise ValueError("acp_closed")
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                raise ValueError("acp_error")
            if "id" in msg:
                raise ValueError("unexpected_provider_tool")
            if msg.get("method") != "session/update":
                continue
            params = msg.get("params")
            if not isinstance(params, dict) or params.get("sessionId") != self.sid:
                continue
            change = params.get("update")
            self._options(change)
            self._verify()
            if change.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                raise ValueError("unexpected_provider_tool")
            if change.get("sessionUpdate") in ("agent_message_chunk", "agent_thought_chunk"):
                raise ValueError("acp_error")
        raise ValueError("acp_error")

    def _start(self):
        self._check_cancelled()
        model = self.model
        if model is not None and model not in VIDEO_MODELS:
            raise ValueError("model_unavailable")
        self.seq = 0
        self.frames = Queue()
        self.settings = {}
        self.sid = None
        self._writer = None
        args = ["agy", "acp", "--gemini-dir", self._profile, "--app-data-dir", "atlas",
                "--sandbox", "--include-default-customizations=false"]
        self.child = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=self.cwd, env=self._env, text=True, start_new_session=self.stopped is not None)
        # Bind the pipe and queue to this generation. A delayed old reader may
        # never feed notifications, replies, or EOF into a replacement session.
        self.reader = Thread(target=self._read, args=(self.child.stdout, self.frames), daemon=True)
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
            self.needs_reset = False
        except BaseException:
            self._shutdown(fast=self._interrupt is not None)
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

    @staticmethod
    def _read(stream, frames):
        try:
            for line in stream:
                frames.put(json.loads(line))
        except (OSError, ValueError):
            pass
        finally:
            frames.put(None)

    @staticmethod
    def _write(stream, packet, result):
        try:
            print(packet, file=stream, flush=True)
        except (OSError, ValueError):
            result.put(False)
        else:
            result.put(True)

    def send(self, **fields):
        packet = json.dumps({"jsonrpc": "2.0", **fields})
        self._check_cancelled()
        if self._interrupt is None:
            print(packet, file=self.child.stdin, flush=True)
            return
        # A full pipe during MP4 upload must not block a steering request.
        result = Queue()
        self._writer = Thread(target=self._write, args=(self.child.stdin, packet, result), daemon=True)
        self._writer.start()
        deadline = monotonic() + 90
        while monotonic() < deadline:
            self._check_cancelled()
            try:
                sent = result.get(timeout=.03)
            except Empty:
                continue
            self._writer = None
            self._check_cancelled()
            if not sent:
                raise ValueError("acp_closed")
            return
        raise ValueError("provider_timeout")

    def _check_cancelled(self):
        if self.stopped is not None and self.stopped.is_set():
            raise ValueError("cancelled")
        if self._interrupt is not None and self._interrupt.is_set():
            raise ValueError("interrupted")

    def rpc(self, verb, **inputs):
        self._check_cancelled()
        self.seq += 1
        self.send(id=self.seq, method=verb, params=inputs)
        if verb == "session/prompt" and hasattr(self._interrupt, "media_sent"):
            self._interrupt.media_sent()
        deadline = monotonic() + 90
        while monotonic() < deadline:
            self._check_cancelled()
            try:
                msg = self.frames.get(timeout=.03 if self._interrupt is not None else .15)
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

    def ask(self, prompt, *, video=None, interrupt=None):
        """Stop one turn with interrupt; a new turn reconnects and verifies the same model.

        On ValueError('interrupted'), pass a fresh event and the complete updated
        instructions. Never re-use replies or history from the cancelled ACP session.
        """
        if self._closed:
            raise ValueError("acp_closed")
        self._interrupt = interrupt
        try:
            self._check_cancelled()
            if self.needs_reset:
                self._resume()
            return self._ask(prompt, video)
        except ValueError as exc:
            if str(exc) in ("interrupted", "cancelled", "provider_timeout", "unexpected_provider_tool"):
                self.parts = []
                self.needs_reset = str(exc) == "interrupted"
                self._closed = not self.needs_reset
                self._shutdown(fast=True, notify=True)
            raise
        finally:
            self._interrupt = None

    def alternate(self, prompt, video, interrupt):
        """One independent turn with fresh media under the same profile and verified settings.

        ACP replies carry a session ID but no request ID on partial text.
        Concurrent prompts must never share a reader or session history.
        """
        if self.model not in VIDEO_MODELS or self.stopped is None:
            raise ValueError("model_not_confirmed")
        peer = Session(self._profile, self.cwd, self._env, self.model, interrupt)
        try:
            return peer.ask(prompt, video=video, interrupt=interrupt)
        finally:
            peer._shutdown(fast=True)

    def accept_alternate(self, prior_turns):
        # The pending session may have ended just as the newer answer arrived.
        # Its old history must never be used after the refreshed plan wins.
        self._shutdown(fast=True)
        self.needs_reset = True
        self.turns = prior_turns + 1

    def _ask(self, prompt, video):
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
        self._check_cancelled()
        self._verify()
        text = "".join(self.parts).strip()
        if not isinstance(result, dict) or result.get("stopReason") != "end_turn" or not text:
            raise ValueError("incomplete")
        self._check_cancelled()
        self.turns += 1
        return text

    def close(self):
        self._closed = True
        self.needs_reset = False
        self._shutdown()

    def _shutdown(self, *, fast=False, notify=False):
        if self._preparation is not None:
            self._preparation.close()
            self._preparation = None
        child, self.child = self.child, None
        if child is None:
            return
        writer = self._writer
        if child.poll() is None:
            if notify and writer:
                writer.join(timeout=.01)
            if notify and self.sid and not (writer and writer.is_alive()):
                packet = json.dumps({"jsonrpc": "2.0", "method": "session/cancel",
                                     "params": {"sessionId": self.sid}})
                writer = Thread(target=self._write, args=(child.stdin, packet, Queue()), daemon=True)
                writer.start()
                writer.join(timeout=.04)
            if self.stopped is not None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                child.terminate()
            try:
                child.wait(.15 if fast else 3)
            except subprocess.TimeoutExpired:
                if self.stopped is not None:
                    with suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
                else:
                    child.kill()
                child.wait()
        self.reader.join(timeout=.1 if fast else 1)
        if writer:
            writer.join(timeout=.05)
        # Never wait on a pipe's Python I/O lock while a delayed thread owns it.
        if not (writer and writer.is_alive()):
            with suppress(OSError):
                child.stdin.close()
        if not self.reader.is_alive():
            with suppress(OSError):
                child.stdout.close()
        self.sid = None
        self.frames = Queue()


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
