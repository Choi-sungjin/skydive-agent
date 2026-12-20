"""Fixed or low-latency segments from one ScreenCaptureKit window stream."""
from collections import deque
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from struct import Struct
import subprocess
from threading import Condition, Event, Lock, Thread
from time import monotonic

STREAM = Path(__file__).resolve().parents[1] / ".build/window-stream"
W, H, FPS, FRAMES = 384, 256, 4, 12
PROMPT = "Describe what changed from the beginning to the end of this video in one short sentence."
_model = None
_inference = Lock()
LIVE_HEADER = Struct("!4sQQQ")  # SDV1, slot, sample time, SCK observation time (ns)


@dataclass(frozen=True)
class Sample:
    number: int
    sampled: float
    observed: float
    pixels: bytes = field(repr=False)


@dataclass(frozen=True)
class Segment:
    pixels: object = field(repr=False)
    first: int
    last: int
    started: float
    ended: float
    held: int = 0
    grid: bytes = field(default=b"", repr=False, compare=False)


def _recent(samples, after, since, fps, now):
    """Only a contiguous, recent suffix is eligible. Never bridge a stream gap."""
    tail = []
    for sample in reversed(samples):
        if (sample.number <= after or sample.sampled <= since or sample.observed <= since
                or now - sample.sampled > len(samples) / fps + .1):
            break
        if tail and (tail[-1].number != sample.number + 1
                     or tail[-1].sampled - sample.sampled > 2 / fps):
            break
        tail.append(sample)
    if (len(tail) < 2 or now - tail[0].sampled > 3 / fps
            or tail[0].observed == tail[-1].observed):
        return ()
    tail.reverse()
    return tail


def _motion_start(samples):
    """Keep the most recent burst of motion with one leading frame.

    Compare a sparse grid only to select the start of the clip. No frames
    inside the retained interval are reordered, synthesized or removed.
    """
    start = len(samples) - 2
    last_change = None
    # Odd stride traverses all BGRA channels; compare all bytes in small buffers.
    stride = min(257, (len(samples[0].pixels) // 8192) | 1)
    for i in range(len(samples) - 1, 0, -1):
        if last_change is not None and last_change - i > 2:
            break
        if samples[i].pixels[::stride] != samples[i - 1].pixels[::stride]:
            start = i - 1
            last_change = i
    # A held output alone is not a second observation from ScreenCaptureKit.
    while start and samples[start].observed == samples[-1].observed:
        start -= 1
    return start


def availability(*, hd=False, sequence=False):
    if not STREAM.is_file():
        return dict(ok=False, error="build_native_first")
    try:
        p = subprocess.run([STREAM, "--status"], capture_output=True, timeout=5,
                           env=dict(os.environ, SKYDIVE_LIVE_HD=str(int(hd)), SKYDIVE_LIVE_SEQUENCE=str(int(sequence)),
                                    SKYDIVE_LIVE_REALTIME="0"))
        return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return dict(ok=False, error="stream_unavailable")


class WindowVideo:
    """One producer with bounded history. Inference never blocks the reader."""

    def __init__(self, app, *, browser_pid=None, document=None, hd=False, window=None, sequence=False,
                 realtime=False, preview=None, child_root=None, foreground=False):
        self.app = app
        self.hd = hd
        self.sequence = sequence
        self.realtime = realtime
        self.preview = preview if realtime else None
        self.previewer = None
        self.width, self.height, self.fps = (1024, 640, 6) if hd else (W, H, FPS)
        if sequence:
            self.width, self.height, self.fps = 768, 480, 2
        self.frames = self.fps * 3
        if realtime:
            self.fps = 6
            self.frames = 6 if sequence else 9
        self.size = self.width * self.height * 4
        if foreground and (window is None or not realtime or browser_pid is not None or document is not None):
            raise ValueError("invalid_foreground_binding")
        if child_root is not None:
            # Match the signed pid_t and unsigned CGWindowID checks in ChildTarget.
            owner = getattr(window, "pid", None)
            number = getattr(window, "window", None)
            if (app not in ("gazebo", "mujoco")
                    or any(type(v) is not int or not 1 < v < 2**31 for v in (child_root, owner))
                    or type(number) is not int or not 0 < number < 2**32
                    or browser_pid is not None or document is not None):
                raise ValueError("invalid_simulator_binding")
            self.selector = ["--watch-front-child" if foreground else "--watch-child",
                             str(child_root), str(owner), str(number)]
        elif window is not None:
            self.selector = ["--watch-front-window" if foreground else "--watch-window",
                             str(window.pid), window.bundle, str(window.window)]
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
        self.received = 0  # SDV1 serials can skip when capture misses a tick.
        self.error = None
        self.proc = None
        self.reader = None

    def start(self, cancelled):
        info = availability(sequence=True) if self.sequence else availability(hd=self.hd)
        if not info.get("ok") or not info.get("permission"):
            raise RuntimeError(info.get("error") or "screen_permission_required")
        if self.realtime and info.get("realtime_protocol") != "SDV1":
            raise RuntimeError("build_native_first")
        fps = info.get("realtime_fps" if self.realtime else "fps")
        if (info.get("width"), info.get("height"), fps, info.get("format")) != (self.width, self.height, self.fps, "BGRA"):
            raise RuntimeError("stream_format_changed")
        if cancelled.is_set():
            raise RuntimeError("cancelled")
        self.proc = subprocess.Popen([STREAM, *self.selector], stdout=subprocess.PIPE,
                                     env=dict(os.environ, SKYDIVE_LIVE_HD=str(int(self.hd)),
                                              SKYDIVE_LIVE_SEQUENCE=str(int(self.sequence)),
                                              SKYDIVE_LIVE_REALTIME=str(int(self.realtime))),
                                     stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.reader = Thread(target=self._read, daemon=True)
        if self.preview is not None:
            self.previewer = Thread(target=self._preview, args=(cancelled,), daemon=True)
            self.previewer.start()
        self.reader.start()
        Thread(target=self._cancel, args=(cancelled,), daemon=True).start()

    def _preview(self, cancelled):
        """One latest-frame subscriber. Never call UI code on the capture reader."""
        try:
            import numpy as np
            step = max(1, round(self.width / 240))
            last = 0
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.done.is_set() or self.count > last)
                    if self.done.is_set() or cancelled.is_set():
                        return
                    latest = self.samples[-1]
                    last = latest.number
                bgra = np.frombuffer(latest.pixels, dtype=np.uint8).reshape(self.height, self.width, 4)
                rgb = bgra[::step, ::step, 2::-1]
                if not self.done.is_set() and not cancelled.is_set():
                    self.preview((rgb.shape[1], rgb.shape[0], rgb.tobytes()))
        except Exception:
            # An optional display failure must not stop the independent stream.
            pass
        finally:
            try:
                self.preview(None)
            except Exception:
                pass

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
                packet = self._packet()
                if packet is None:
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
                        self.received += 1
                        self.count = packet.number if self.realtime else self.count + 1
                        self.changed.notify_all()
        except ValueError:
            self.error = "invalid_stream_packet"
        except OSError:
            self.error = "window_stream_failed"
        finally:
            self.done.set()
            with self.changed:
                self.changed.notify_all()

    def _packet(self):
        if self.realtime:
            header = self.proc.stdout.read(LIVE_HEADER.size)
            if not header:
                return None
            if len(header) != LIVE_HEADER.size:
                raise ValueError("short header")
            magic, number, sampled, observed = LIVE_HEADER.unpack(header)
            if (magic != b"SDV1" or number <= self.count or not 0 < observed <= sampled
                    or sampled / 1e9 > monotonic() + .1
                    or (self.samples and (sampled / 1e9 <= self.samples[-1].sampled
                                          or observed / 1e9 < self.samples[-1].observed))):
                raise ValueError("invalid timing")
        pixels = self.proc.stdout.read(self.size)
        if len(pixels) != self.size:
            return None
        if self.realtime:
            return Sample(number, sampled / 1e9, observed / 1e9, pixels)
        return pixels

    def _pixels(self, packets):
        raw = b"".join(packets)
        if self.hd:
            return raw
        import numpy as np
        bgra = np.frombuffer(raw, dtype=np.uint8).reshape(len(packets), self.height, self.width, 4)
        return bgra[:, :, :, 2::-1].copy()

    def latest(self, after, cancelled, *, since=0.0, blocking=True):
        """Wait for at least two new stream samples after the last action."""
        if not self.realtime:
            raise RuntimeError("stream_format_changed")
        deadline = monotonic() + 12
        with self.changed:
            while not self.done.is_set() and not cancelled.is_set():
                now = monotonic()
                recent = _recent(self.samples, after, since, self.fps, now)
                if recent:
                    break
                if not blocking:
                    return None
                if now >= deadline:
                    raise RuntimeError("video_timeout")
                self.changed.wait(timeout=.1)
            else:
                raise RuntimeError("cancelled" if cancelled.is_set() else self.error or "stream_stopped")
        # Release the producer lock before inspecting changes or copying pixels.
        selected = recent[_motion_start(recent):]
        first, last = selected[0], selected[-1]
        pixels = self._pixels([s.pixels for s in selected])
        held = sum(a.observed == b.observed for a, b in zip(selected, selected[1:]))
        from .rolling import sample
        return Segment(pixels, first.number, last.number, first.sampled, last.sampled, held, sample(last.pixels))

    def clip(self, after, cancelled):
        if self.realtime:
            raise RuntimeError("stream_format_changed")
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
        return self._pixels(raw), count

    def close(self):
        self.done.set()
        with self.changed:
            self.changed.notify_all()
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
        if self.previewer:
            self.previewer.join(timeout=.25)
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
