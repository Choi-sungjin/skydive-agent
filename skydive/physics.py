"""One owned simulator, a bounded in-memory video stream, and checked controls."""

from collections import deque
import json
from pathlib import Path
import subprocess
import sys
from threading import Condition, Thread
from time import monotonic

from .identity import badge
from .ipc import _unique_object
from .physics_view import COMMANDS, WIDTH, HEIGHT, FPS


def _valid_frame(row, engine, now):
    """Validate the renderer's packet header before using its pixels or ack."""
    return (
        type(row) is dict
        and type(row.get("state")) is dict
        and row["state"].get("engine") == engine
        and type(row.get("n")) is int
        and row["n"] > 0
        and type(row.get("ack")) is int
        and row["ack"] >= 0
        and type(row.get("ts")) in (float, int)
        and 0 < row["ts"] <= now
        and type(row.get("focus")) is bool
        and type(row.get("pos")) is list
        and len(row["pos"]) == 3
        and all(type(v) in (int, float) and -1e6 <= v <= 1e6 for v in row["pos"])
    )


def changed(op, before, after):
    if op in ("pause", "play"):
        return after["paused"] == (op == "pause")
    if op in ("top", "side"):
        return after["camera"] == op
    if op.startswith(("trail_", "marker_", "target_")):
        k, v = op.split("_")
        return after[k] == v
    if op == "reset":
        return after["run_id"] > before["run_id"]
    if op not in COMMANDS:
        return False
    key = "speed" if op in ("slower", "faster") else op.split("_")[0]
    return after[key] > before[key] if op.endswith("_up") or op == "faster" else after[key] < before[key]


class PhysicsWindow:
    def __init__(self, engine, agent, preview=None):
        if engine not in ("mujoco", "gazebo"):
            raise ValueError("invalid_engine")
        self.name = engine
        self.agent = agent
        self.preview = preview
        self.frames = deque(maxlen=9)
        self.changed = Condition()
        self.proc = None
        self.closed = False
        self.count = 0
        self._delivered = 0
        self.serial = 0
        self.reply = None

    def start(self):
        if self.proc or self.closed:
            raise ValueError("invalid_viewer")
        proc = self.proc = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("physics_view.py")),
                self.name,
                badge(self.agent),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=dict(HOME=str(Path.home()), PATH="/opt/homebrew/bin:/usr/bin:/bin"),
            start_new_session=True,
        )
        self.reader = Thread(target=self._read, args=(proc,), daemon=True)
        self.reader.start()
        try:
            self.wait_for(lambda: len(self.frames) >= 2, 20)
            return self
        except BaseException:
            self.close()
            raise

    def _read(self, proc):
        import numpy as np

        size = WIDTH * HEIGHT * 3
        try:
            while True:
                header = proc.stdout.readline(65536)
                if not header.endswith(b"\n"):
                    break
                row = json.loads(header, object_pairs_hook=_unique_object)
                if not _valid_frame(row, self.name, monotonic()):
                    break
                pixels = proc.stdout.read(size)
                if len(pixels) != size:
                    break
                image = np.frombuffer(pixels, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)
                with self.changed:
                    if (
                        self.closed
                        or row["n"] != self.count + 1
                        or row["ack"] > self.serial
                        or (
                            self.frames
                            and (
                                row["ts"] <= self.frames[-1][0]["ts"]
                                or row["ack"] < self.frames[-1][0]["ack"]
                            )
                        )
                    ):
                        break
                    if row["ack"] == self.serial and self.reply is None:
                        self.reply = row
                    self.frames.append((row, image))
                    self.count = row["n"]
                    self.changed.notify_all()
                preview = self.preview
                if preview:
                    preview((256, 160, image[::3, ::3].tobytes()))
        except (ValueError, KeyError, OSError, TypeError, RecursionError):
            pass
        finally:
            with self.changed:
                self.closed = True
                self.changed.notify_all()

    def wait_for(self, condition, timeout, stop=None):
        end = monotonic() + timeout
        with self.changed:
            while not self.closed:
                if stop and stop.is_set():
                    raise ValueError("interrupted")
                if condition():
                    return
                if monotonic() >= end:
                    raise ValueError("simulator_timeout")
                self.changed.wait(0.04)
            raise ValueError("simulator_closed")

    def command(self, op):
        if op not in (*COMMANDS, "focus", "sample") or not self.proc or self.closed:
            raise ValueError("invalid_sim_command")
        with self.changed:
            before = self.frames[-1][0]["state"]
            self.serial += 1
            self.reply = None
            self.proc.stdin.write(f"{self.serial}:{op}\n".encode())
            self.proc.stdin.flush()
        self.wait_for(lambda: self.reply is not None, 12)
        if op == "sample":
            return self.reply["samples"]
        if op == "focus":
            self.wait_for(lambda: self.frames[-1][0]["focus"], 2)
        elif not changed(op, before, self.reply["state"]):
            raise ValueError("simulator_unchanged")
        return self.reply["state"]

    def video(self, stop, *, since=0, sequence=True, count=3, slow_motion=False):
        """Sample consecutive rendered frames from the live OpenGL swap chain."""
        import numpy as np
        from .direct import encode

        if (
            type(count) is not int
            or not 2 <= count <= 6
            or type(sequence) is not bool
            or type(slow_motion) is not bool
            or type(since) not in (int, float)
            or not 0 <= since < float("inf")
        ):
            raise ValueError("invalid_frames")

        def fresh():
            if len(self.frames) < count:
                return False
            now = monotonic()
            rows = [self.frames[-i][0] for i in range(1, count + 1)]
            if not all(_valid_frame(row, self.name, now) for row in rows):
                raise ValueError("invalid_frame_header")
            # Allow overlapping clips but require at least one new image. After
            # a command, all samples must belong to its acknowledged revision.
            return (
                rows[0]["n"] > self._delivered
                and rows[-1]["ts"] > since
                and now - rows[0]["ts"] < 0.6
                and all(row["ack"] == self.serial for row in rows)
                and (
                    rows[0]["state"].get("speed", 1) > 1
                    or count > 4
                    or rows[0]["state"].get("run_id") == rows[-1]["state"].get("run_id")
                )
            )

        with self.changed:
            self.wait_for(fresh, 6, stop)
            packet = list(self.frames)[-count:]
            epoch = self.serial
            self._delivered = packet[-1][0]["n"]
        rows = [r for r, _ in packet]
        if any(b["n"] != a["n"] + 1 or not 0 < b["ts"] - a["ts"] <= 0.55 for a, b in zip(rows, rows[1:])):
            raise ValueError("incomplete_video")
        rgb = np.stack([p for _, p in packet])
        # On a second look the MP4 can present the same unaltered cadence
        # at slower playback. Never interpolate, tile or duplicate samples.
        presentation_fps = 2 if slow_motion and not sequence else FPS
        if sequence:
            video = rgb
        else:
            bgra = np.empty((count, HEIGHT, WIDTH, 4), dtype=np.uint8)
            bgra[..., :3] = rgb[..., ::-1]
            bgra[..., 3] = 255
            video = encode(bgra.tobytes(), WIDTH, HEIGHT, presentation_fps, frames=count)
        age = monotonic() - rows[-1]["ts"]
        if not 0 <= age <= 1 or stop.is_set():
            raise ValueError("interrupted" if stop.is_set() else "stale_video")
        with self.changed:
            if self.closed:
                raise ValueError("simulator_closed")
            if self.serial != epoch:
                raise ValueError("stale_video")
        return video, dict(
            app=self.name,
            frames=count,
            fps=FPS,
            playback_fps=presentation_fps,
            first_frame=rows[0]["n"],
            last_frame=rows[-1]["n"],
            age_ms=round(age * 1000),
            realtime=True,
            width=WIDTH,
            height=HEIGHT,
            duration_ms=round(1000 * (rows[-1]["ts"] - rows[0]["ts"])),
            moving=any(r["pos"] != rows[0]["pos"] for r in rows),
            mime="image/jpeg" if sequence else "video/mp4",
        )

    def close(self):
        proc = self.proc
        if not proc:
            return
        self.proc = None
        self.preview = None
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(2)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(2)
        self.reader.join(timeout=1)
        proc.stdout.close()
        with self.changed:
            self.closed = True
            self.frames.clear()
            self.reply = None
