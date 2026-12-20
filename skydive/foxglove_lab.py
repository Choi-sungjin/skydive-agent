"""Isolated Foxglove Studio 1.87 playback of locally generated simulation MCAP."""

from io import BytesIO
import json
import math
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from .live_scope import local_windows, native_action, window_info

STUDIO = Path.home() / "Applications/Skydive Agent/Foxglove Studio.app"
EXECUTABLE = STUDIO / "Contents/MacOS/Foxglove Studio"
BUNDLE = "dev.foxglove.studio"
VERSION = "1.87.0"
REQUIREMENT = (
    f'anchor apple generic and identifier "{BUNDLE}" and certificate leaf[subject.OU] = "63ZWV795BK"'
)
TOPICS = ("/skydive/position", "/skydive/trajectory", "/skydive/scene")
LABELS = {
    "play": "Play",
    "pause": "Pause",
    "topics": "Topics",
    "loop": "Loop playback",
    "forward": "Seek forward",
    "backward": "Seek backward",
}
FILENAME = "Skydive-physics.mcap"


def _clock(value):
    if not isinstance(value, str):
        return None
    stamp = re.search(r"\b(\d{1,2}):(\d{2}):(\d{2}(?:\.\d+)?)(?: (AM|PM))?", value)
    if not stamp:
        return None
    hours, minutes, seconds, ampm = stamp.groups()
    h = int(hours)
    if ampm:
        h = h % 12 + (12 if ampm == "PM" else 0)
    return h * 3600 + int(minutes) * 60 + float(seconds)


def _trajectory_clock(pid):
    """Require the actual recording title, image panel topic and playback clock."""
    import ApplicationServices as ax

    def attr(node, key):
        error, value = ax.AXUIElementCopyAttributeValue(node, key, None)
        return value if error == 0 else None

    root = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(root, 0.35)
    stack = [w for w in attr(root, "AXWindows") or [] if attr(w, "AXTitle") == FILENAME]
    if len(stack) != 1:
        raise RuntimeError("foxglove_file_unconfirmed")
    clock = None
    visible = False
    for _ in range(650):
        if not stack:
            break
        node = stack.pop()
        role = attr(node, "AXRole")
        if role == "AXTextField":
            clock = _clock(attr(node, "AXValue")) if clock is None else clock
        elif role == "AXStaticText" and attr(node, "AXValue") == TOPICS[1]:
            visible = True
        if visible and clock is not None:
            return clock
        stack.extend(attr(node, "AXChildren") or [])
    raise RuntimeError("foxglove_trajectory_unconfirmed")


def _samples(samples):
    if samples is None:
        samples = [dict(t=i / 10, x=i / 20, z=2 + math.sin(i / 13)) for i in range(201)]
    if not isinstance(samples, (list, tuple)) or not 2 <= len(samples) <= 10000:
        raise ValueError("invalid_telemetry")
    rows = []
    for row in samples:
        if not isinstance(row, dict):
            raise ValueError("invalid_telemetry")
        values = [row.get(k) for k in ("t", "x", "z")]
        if any(type(v) not in (int, float) or not -1e7 <= v <= 1e7 for v in values):
            raise ValueError("invalid_telemetry")
        t, x, z = values
        if t < 0 or (rows and round(t * 1e9) <= round(rows[-1][0] * 1e9)):
            raise ValueError("invalid_telemetry")
        rows.append((t, x, z))
    return rows


def write_mcap(path, samples=None):
    """Encode numeric samples, a time-synchronized trajectory plot and a 3D trace."""
    from mcap.writer import Writer
    from mcap_protobuf.schema import register_schema
    from foxglove_schemas_protobuf.CompressedImage_pb2 import CompressedImage
    from foxglove_schemas_protobuf.SceneUpdate_pb2 import SceneUpdate
    from PIL import Image, ImageDraw, ImageFont

    rows = _samples(samples)
    xs, zs = [r[1] for r in rows], [r[2] for r in rows]
    left, low = min(xs), min(zs)
    scale = min(536 / max(0.001, max(xs) - left), 214 / max(0.001, max(zs) - low))
    points = [(52 + (x - left) * scale, 280 - (z - low) * scale) for _, x, z in rows]
    font = ImageFont.load_default(size=20)
    background = Image.new("RGB", (640, 360), "#101d2b")
    draw = ImageDraw.Draw(background)
    draw.text((32, 18), "SKYDIVE   /   SIMULATION     X-Z", font=font, fill="#f5fcff")
    for i in range(6):
        draw.line((46, 65 + 44 * i, 600, 65 + 44 * i), fill="#2d4054")
    draw.line(points, fill="#506780", width=3)
    visual_count = 0
    with Path(path).open("xb") as handle:
        writer = Writer(handle)
        writer.start()
        schema = {"type": "object", "properties": {k: {"type": "number"} for k in ("t", "x", "z")}}
        sid = writer.register_schema("skydive.Position", "jsonschema", json.dumps(schema).encode())
        pos = writer.register_channel(TOPICS[0], "json", sid)
        camera = writer.register_channel(TOPICS[1], "protobuf", register_schema(writer, CompressedImage))
        scene = writer.register_channel(TOPICS[2], "protobuf", register_schema(writer, SceneUpdate))
        stride = max(1, math.ceil(len(rows) / 300))
        for i, (t, x, z) in enumerate(rows):
            ts = 1700000000000000000 + round(t * 1e9)
            writer.add_message(pos, ts, json.dumps(dict(t=t, x=x, z=z)).encode(), ts, i)
            if i % stride and i != len(rows) - 1:
                continue
            image = background.copy()
            draw = ImageDraw.Draw(image)
            draw.line(points[: i + 1], fill="#4de6c2", width=5)
            u, v = points[i]
            draw.ellipse((u - 8, v - 8, u + 8, v + 8), fill="#ffcc56")
            draw.text((32, 308), f"t  {t:.2f} s     x  {x:.3g}     z  {z:.3g}", fill="white", font=font)
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=88)
            msg = CompressedImage(frame_id="map", format="jpeg", data=buffer.getvalue())
            msg.timestamp.FromNanoseconds(ts)
            writer.add_message(camera, ts, msg.SerializeToString(), ts, visual_count)
            update = SceneUpdate()
            entity = update.entities.add(id="skydive", frame_id="map")
            entity.timestamp.FromNanoseconds(ts)
            sphere = entity.spheres.add()
            sphere.pose.orientation.w = 1
            sphere.pose.position.x = x
            sphere.pose.position.z = z
            sphere.size.x = sphere.size.y = sphere.size.z = 0.25
            sphere.color.r, sphere.color.g, sphere.color.a = 1, 0.8, 1
            if i:
                line = entity.lines.add(thickness=0.04)
                line.pose.orientation.w = 1
                line.color.g, line.color.b, line.color.a = 1, 0.8, 1
                for _, px, pz in rows[: i + 1 : stride]:
                    line.points.add(x=px, z=pz)
            writer.add_message(scene, ts, update.SerializeToString(), ts, visual_count)
            visual_count += 1
        writer.finish()
    return dict(
        samples=len(rows), frames=visual_count, topics=list(TOPICS), duration=rows[-1][0] - rows[0][0]
    )


def installed():
    try:
        with (STUDIO / "Contents/Info.plist").open("rb") as source:
            info = plistlib.load(source)
        return (
            info.get("CFBundleIdentifier") == BUNDLE
            and info.get("CFBundleShortVersionString") == VERSION
            and EXECUTABLE.resolve(strict=True) == EXECUTABLE
            and subprocess.run(
                ["/usr/bin/codesign", "--verify", "--strict", "-R=" + REQUIREMENT, STUDIO],
                capture_output=True,
                timeout=10,
            ).returncode
            == 0
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


class FoxgloveLab:
    def __init__(self):
        self.process = self.temp = self._window = None
        self.recording = {}
        self._origin = self._last_clock = None
        self._progress = False

    def window(self):
        if not self.process or self.process.poll() is not None:
            raise RuntimeError("foxglove_closed")
        candidates = [
            window_info(w)
            for w in local_windows()
            if w["pid"] == self.process.pid and w["bundle"] == BUNDLE
        ]
        if len(candidates) != 1 or (self._window and candidates[0] != self._window):
            raise RuntimeError("foxglove_window_unavailable")
        self._window = candidates[0]
        return self._window

    def _view(self, agent):
        result = native_action("inspect", self.window(), agent=agent)
        if not result.get("ok"):
            raise RuntimeError("foxglove_inspection_failed")
        return result

    def _press(self, view, label, *, agent):
        if label not in (*LABELS.values(), "Maybe later"):
            raise ValueError("unknown_foxglove_action")
        choices = [e for e in view["elements"] if e["label"] == label and e["actions"] == ["click"]]
        if len(choices) != 1:
            raise RuntimeError("foxglove_control_unavailable")
        result = native_action(
            "click", self.window(), index=choices[0]["index"], snapshot=view["snapshot"], agent=agent
        )
        if not result.get("ok"):
            raise RuntimeError("foxglove_control_failed")

    def start(self, samples=None, timeout=22, *, before_effect=None, agent="Skydive"):
        def check():
            if before_effect:
                before_effect()

        check()
        if self.process is not None:
            raise RuntimeError("foxglove_already_open")
        if not installed():
            raise RuntimeError("foxglove_studio_required")
        self.temp = TemporaryDirectory(prefix="skydive-fox-", ignore_cleanup_errors=True)
        try:
            home = Path(self.temp.name).resolve()
            for part in ("profile", "Library", "config", "cache", "tmp"):
                (home / part).mkdir(mode=0o700)
            file = home / FILENAME
            self.recording = write_mcap(file, samples)
            env = dict(
                HOME=str(home),
                CFFIXED_USER_HOME=str(home),
                TMPDIR=str(home / "tmp") + "/",
                XDG_CONFIG_HOME=str(home / "config"),
                XDG_CACHE_HOME=str(home / "cache"),
                LANG="en_US.UTF-8",
                PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            )
            args = [
                EXECUTABLE,
                f"--user-data-dir={home}/profile",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-crash-reporter",
                "--disable-breakpad",
                "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                "--no-first-run",
                "--force-renderer-accessibility",
                "--use-mock-keychain",
                "--password-store=basic",
                file,
            ]
            check()
            self.process = subprocess.Popen(
                args,
                env=env,
                cwd=home,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            deadline = monotonic() + timeout
            while monotonic() < deadline and self.process.poll() is None:
                check()
                try:
                    view = self._view(agent)
                    labels = {item["label"] for item in view["elements"]}
                    if "Maybe later" in labels:
                        check()
                        self._press(view, "Maybe later", agent=agent)
                    elif "Play" in labels and "Topics" in labels:
                        check()
                        self._press(view, "Topics", agent=agent)
                        return dict(self.status(agent=agent), action="start")
                except RuntimeError:
                    pass
                sleep(0.25)
            raise RuntimeError("foxglove_start_failed")
        except BaseException:
            self.close()
            raise

    def status(self, *, agent="Skydive"):
        labels = {e["label"] for e in self._view(agent)["elements"]}
        if len(labels & {"Play", "Pause"}) != 1:
            raise RuntimeError("foxglove_playback_unconfirmed")
        playing = "Pause" in labels
        clock = _trajectory_clock(self.window().pid)
        if self._origin is None:
            self._origin = clock
        if playing and self._last_clock is not None and clock != self._last_clock:
            self._progress = True
        self._last_clock = clock
        # Studio initially positions the timeline a few ms after its start.
        # A loop just before that offset must not look like a whole day.
        position = max(0.0, (clock - self._origin + 1) % 86400 - 1)
        return dict(
            ok=True,
            action="status",
            playing=playing,
            version=VERSION,
            position=round(position, 3),
            trajectory_visible=True,
            progress_verified=self._progress,
            **self.recording,
        )

    def action(self, action, *, agent="Skydive"):
        if not isinstance(action, str) or action not in LABELS:
            raise ValueError("unknown_foxglove_action")
        self._press(self._view(agent), LABELS[action], agent=agent)
        if action == "play":
            self._progress = False
            self._last_clock = None
        reply = self.status(agent=agent)
        if action == "play" and reply["playing"]:
            sleep(0.25)
            reply = self.status(agent=agent)
        if action == "play" and not reply["progress_verified"]:
            raise RuntimeError("foxglove_clock_stalled")
        if action in ("play", "pause") and reply["playing"] != (action == "play"):
            raise RuntimeError("foxglove_playback_unconfirmed")
        return dict(reply, action=action)

    def close(self):
        proc = self.process
        if proc and proc.poll() is None:
            try:
                if os.getpgid(proc.pid) != proc.pid:
                    raise RuntimeError("foxglove_owner_changed")
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=3)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=2)
        if self.temp:
            self.temp.cleanup()
        self.temp = self.process = self._window = self._origin = self._last_clock = None
        self._progress = False
        return {"ok": True, "action": "close", "closed": True}
