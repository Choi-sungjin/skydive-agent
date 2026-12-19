"""Short overlapping clips from a single ScreenCaptureKit stream. No image files."""
from collections import deque
import json
import os
from pathlib import Path
import subprocess
from threading import Condition, Event, Lock, Thread
from time import monotonic

STREAM = Path(__file__).resolve().parents[1] / ".build/window-stream"
W, H, FPS, FRAMES = 384, 256, 4, 12
PROMPT = "Describe what changed from the beginning to the end of this video in one short sentence."
_model = None
_inference = Lock()


def availability(*, hd=False, sequence=False):
    if not STREAM.is_file():
        return dict(ok=False, error="build_native_first")
    try:
        p = subprocess.run([STREAM, "--status"], capture_output=True, timeout=5,
                           env=dict(os.environ, SKYDIVE_LIVE_HD=str(int(hd)), SKYDIVE_LIVE_SEQUENCE=str(int(sequence))))
        return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return dict(ok=False, error="stream_unavailable")


class WindowVideo:
    """One producer with a bounded three-second history, even if inference lags."""

    def __init__(self, app, *, browser_pid=None, document=None, hd=False, window=None, sequence=False):
        self.app = app
        self.hd = hd
        self.sequence = sequence
        self.width, self.height, self.fps = (1024, 640, 6) if hd else (W, H, FPS)
        if sequence:
            self.width, self.height, self.fps = 768, 480, 2
        self.frames = self.fps * 3
        self.size = self.width * self.height * 4
        if window is not None:
            self.selector = ["--watch-window", str(window.pid), window.bundle, str(window.window)]
        elif app == "browser":
            if type(browser_pid) is not int or browser_pid < 2:
                raise ValueError("missing_owned_browser")
            self.selector = ["--watch-browser", str(browser_pid)]
        elif document is not None:
            self.selector = ["--watch-document", app, document]
        else:
            self.selector = ["--watch", app]
        self.samples = deque(maxlen=self.frames)
        self.changed = Condition()
        self.done = Event()
        self.count = 0
        self.error = None
        self.proc = None
        self.reader = None

    def start(self, cancelled):
        info = availability(sequence=True) if self.sequence else availability(hd=self.hd)
        if not info.get("ok") or not info.get("permission"):
            raise RuntimeError(info.get("error") or "screen_permission_required")
        if (info["width"], info["height"], info["fps"], info["format"]) != (self.width, self.height, self.fps, "BGRA"):
            raise RuntimeError("stream_format_changed")
        if cancelled.is_set():
            raise RuntimeError("cancelled")
        self.proc = subprocess.Popen([STREAM, *self.selector], stdout=subprocess.PIPE,
                                     env=dict(os.environ, SKYDIVE_LIVE_HD=str(int(self.hd)), SKYDIVE_LIVE_SEQUENCE=str(int(self.sequence))),
                                     stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()
        Thread(target=self._cancel, args=(cancelled,), daemon=True).start()

    def _cancel(self, cancelled):
        # Capture must stop promptly even while a model is busy generating text.
        while not self.done.wait(.08):
            if cancelled.is_set():
                if self.proc.poll() is None:
                    self.proc.terminate()
                return

    def _read(self):
        try:
            while not self.done.is_set():
                packet = self.proc.stdout.read(self.size)
                if len(packet) != self.size:
                    self.error = "window_stream_ended"
                    if not self.done.is_set():
                        try:
                            self.error = json.loads(self.proc.stderr.read(1024))["error"]
                        except (ValueError, KeyError):
                            pass
                    return
                with self.changed:
                    if not self.done.is_set():
                        self.samples.append(packet)
                        self.count += 1
                        self.changed.notify_all()
        except OSError:
            self.error = "window_stream_failed"
        finally:
            self.done.set()
            with self.changed:
                self.changed.notify_all()

    def clip(self, after, cancelled):
        deadline = monotonic() + 12
        with self.changed:
            while not self.done.is_set() and not cancelled.is_set():
                if len(self.samples) == self.frames and self.count >= after + self.frames // 2:
                    raw, count = tuple(self.samples), self.count
                    break
                if monotonic() >= deadline:
                    raise RuntimeError("video_timeout")
                self.changed.wait(timeout=.2)
            else:
                raise RuntimeError(self.error or "cancelled")
        if self.hd:
            return b"".join(raw), count
        import numpy as np
        bgra = np.frombuffer(b"".join(raw), dtype=np.uint8).reshape(self.frames, self.height, self.width, 4)
        return bgra[:, :, :, 2::-1].copy(), count

    def close(self):
        self.done.set()
        if self.proc and not self.proc.stdout.closed:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.reader.join(timeout=1)
            self.proc.stdout.close()
            self.proc.stderr.close()
        with self.changed:
            self.samples.clear()
            self.changed.notify_all()


def load_model():
    global _model
    with _inference:
        if _model is None:
            from .video_model import VideoModel
            _model = VideoModel()
        return _model


def describe(frames, question=PROMPT):
    return load_model().describe(frames, float(FPS), question or PROMPT)


def observe(app, question, cancelled, publish=None):
    """When publish is set, keep a live local subscription until explicitly stopped."""
    stream = WindowVideo(app)
    count = 0
    try:
        stream.start(cancelled)
        while not cancelled.is_set():
            frames, count = stream.clip(count, cancelled)
            if publish is None:
                stream.close()
            changes = numeric_changes(frames) if app == "calculator" else []
            if cancelled.is_set():
                break
            answer = describe(frames, question)
            del frames
            if cancelled.is_set():
                break
            result = dict(ok=True, app=app, action="video", description=answer,
                          fps=FPS, frames=FRAMES, through_frame=count)
            if changes:
                result["readout"] = changes
            if publish is None:
                return result
            publish(result)
    except RuntimeError as exc:
        code = str(exc)
        if code.isascii() and code.replace("_", "").isalpha() and len(code) < 60:
            return dict(ok=False, error=code)
        return dict(ok=False, error="video_inference_failed")
    except (ImportError, OSError):
        return dict(ok=False, error="video_setup_required")
    except Exception:
        return dict(ok=False, error="video_unavailable")
    finally:
        stream.close()
    return dict(ok=False, error="cancelled")


def numeric_changes(frames):
    helper = STREAM.with_name("readout")
    if not helper.is_file():
        return []
    try:
        result = subprocess.run([helper], input=frames.tobytes(), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5)
        return json.loads(result.stdout).get("changes", [])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
