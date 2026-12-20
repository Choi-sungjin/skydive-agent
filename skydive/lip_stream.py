"""A private video-only Korean reader, alive only while the user is dictating."""
from collections import deque
import json
from pathlib import Path
import subprocess
import sys
from threading import Condition, Event, Thread, Timer

from . import lip_model
from .lip_capture import ERRORS, Take, model_items, video_bytes
from .lipreading import signature


class LiveTake(Take):
    """One camera and one warmed, isolated decoder. No dictionary or prompt input."""

    def __init__(self, emit, *, test_video=None):
        super().__init__(emit)
        self.camera = Take(emit)
        self.test_video = test_video
        self.condition = Condition()
        self.pending = deque()
        self.finished = False
        self.failure = None
        self.words = []
        self.segments = 0
        self.sample = None

    def finish(self):
        self.camera.finish()

    def stop(self):
        super().stop()
        self.camera.stop()
        with self.condition:
            self.condition.notify_all()

    def push(self, rows, *, final):
        # A pending preview is always superseded by a newer view of the same
        # utterance. Never skip or reorder a completed utterance.
        with self.condition:
            if self.pending and not self.pending[-1][1]:
                self.pending.pop()
            if len(self.pending) >= 3:
                if final:
                    raise ValueError("model_timeout")
                return
            self.pending.append((rows, final))
            self.condition.notify()

    def _exchange(self, child, rows=None, final=False):
        # Bound both a blocked write and a stalled decoder (including startup).
        expired = Event()

        def timeout():
            expired.set()
            self._kill()

        timer = Timer(35, timeout)
        timer.start()
        try:
            if rows is not None:
                pixels = video_bytes(rows, preview=not final)
                count = len(pixels) // lip_model.PATCH_BYTES
                child.stdin.write((b"F " if final else b"P ") + str(count).encode() + b"\n")
                child.stdin.write(pixels)
                child.stdin.flush()
                del pixels
            raw = child.stdout.readline(16385)
            if not raw.endswith(b"\n") or len(raw) > 16384:
                raise ValueError("model_unavailable")
            if rows is None:
                if json.loads(raw) != {"ready": True}:
                    raise ValueError("model_unavailable")
                return
            return model_items(raw)
        except (OSError, ValueError) as exc:
            if expired.is_set():
                raise ValueError("model_timeout") from None
            if str(exc) == "too_short":
                raise
            raise ValueError("model_unavailable") from None
        finally:
            timer.cancel()

    def _decode(self, child):
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.pending or self.finished or self.cancelled.is_set())
                    if self.cancelled.is_set() or not self.pending:
                        return
                    rows, final = self.pending.popleft()
                items = self._exchange(child, rows, final)
                if self.cancelled.is_set():
                    return
                prefix = self.words[0] + " " if self.words else ""
                options = [prefix + item for item in items if len(prefix + item) <= 900]
                if final:
                    self.segments += 1
                    self.sample = signature(rows) if self.segments == 1 else None
                    if options:
                        self.words = options
                del rows
                if options or final:
                    self.emit("partial", (options or self.words or [""])[0])
        except (ValueError, TypeError, OSError, RecursionError, OverflowError) as exc:
            self.failure = str(exc) if str(exc) in ERRORS else "model_unavailable"
            self.camera.stop()

    def _run(self):
        child = worker = None
        try:
            child = self._spawn([sys.executable, "-I", "-B", str(Path(lip_model.__file__).resolve()), "--stream"])
            self._exchange(child)
            worker = Thread(target=self._decode, args=(child,), daemon=True, name="Skydive Korean preview")
            worker.start()
            self.camera.collect(True, test_video=self.test_video, stream=self.push)
            self.emit("stream_end", None)
            with self.condition:
                self.finished = True
                self.condition.notify_all()
            worker.join()
            if self.failure:
                raise ValueError(self.failure)
            if not self.cancelled.is_set():
                if self.sample is not None:
                    self.emit("motion_sample", self.sample)
                self.emit("result", self.words)
        except (ValueError, KeyError, OSError, TypeError, OverflowError, RecursionError, subprocess.SubprocessError) as exc:
            if not self.cancelled.is_set():
                code = self.failure or str(exc)
                self.emit("error", code if code in ERRORS else "camera_unavailable")
        finally:
            self.stop()
            if worker:
                worker.join()
            if child:
                self._release(child)
            self.pending.clear()
            self.sample = None
            self.words = []
            self.closed.set()
