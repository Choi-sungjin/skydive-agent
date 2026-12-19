"""An owned official MuJoCo Simulate viewer on macOS, using the upstream Humanoid.

Physics commands go over a private parent/child pipe. The only macOS UI
operations are resizing and raising the single verified mjpython window.
"""

from collections import deque
from hashlib import sha256
from importlib import metadata
import json
import math
import os
from pathlib import Path
import plistlib
import secrets
import select
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from time import monotonic, sleep

VERSION = "3.17.0"
ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / ".build/mujoco-native/humanoid.xml"
MODEL_URL = (
    f"https://raw.githubusercontent.com/google-deepmind/mujoco/{VERSION}/model/humanoid/humanoid.xml"
)
MODEL_SHA256 = "acc9167550bf20580717a551467e6e8d0d03d1916d24bbe4b734ce11afb99406"
LAUNCHER = Path(sys.executable).parent / "mjpython"
BUNDLE = "org.mujoco.mjpython"
POSES = {
    "stand": None,
    "squat": "squat",
    "one_leg": "stand_on_left_leg",
    "prone": "prone",
    "supine": "supine",
}
CAMERAS = ("side", "back", "top")
ACTIONS = (
    "pause",
    "play",
    "reset",
    "slower",
    "faster",
    *CAMERAS,
    *POSES,
    "joints_on",
    "joints_off",
    "contacts_on",
    "contacts_off",
)
MAX_TRACE = 601


def prepare():
    """Fetch only this release fixture, on explicit request, without replacing user files."""
    from urllib.request import urlopen

    if not os.path.lexists(MODEL):
        if MODEL.parent.resolve() != MODEL.parent:
            raise ValueError("mujoco_model_unavailable")
        with urlopen(MODEL_URL, timeout=20) as response:
            data = response.read(65537)
        if sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError("mujoco_model_unavailable")
        MODEL.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=MODEL.parent) as candidate:
            candidate.write(data)
            candidate.flush()
            os.link(candidate.name, MODEL)
    _xml()
    return dict(ok=True, model="Humanoid", version=VERSION, sha256=MODEL_SHA256)


def _xml():
    try:
        if MODEL.resolve(strict=True) != MODEL or MODEL.stat().st_size > 65536:
            raise ValueError
        data = MODEL.read_bytes()
        if sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError
        return data.decode("utf-8")
    except (OSError, ValueError) as exc:
        raise ValueError("mujoco_model_unavailable") from exc


def _binary():
    try:
        package = metadata.distribution("mujoco")
        binary = package.locate_file("mujoco/MuJoCo_(mjpython).app/Contents/MacOS/mjpython")
        with (binary.parent.parent / "Info.plist").open("rb") as stream:
            bundle = plistlib.load(stream)
        if (
            sys.platform != "darwin"
            or package.version != VERSION
            or bundle.get("CFBundleIdentifier") != BUNDLE
            or bundle.get("CFBundleShortVersionString") != VERSION
            or bundle.get("CFBundleExecutable") != binary.name
            or not all(path.is_file() and os.access(path, os.X_OK) for path in (LAUNCHER, binary))
        ):
            raise ValueError
        return binary.resolve()
    except (OSError, ValueError, metadata.PackageNotFoundError) as exc:
        raise ValueError("mjpython_unavailable") from exc


def installed():
    try:
        _binary()
        _xml()
        return True
    except ValueError:
        return False


class _Humanoid:
    """Advance MjData using MuJoCo's native dynamics. Only the viewer renders."""

    def __init__(self, pose):
        import mujoco as mj

        self.mj = mj
        self.model = mj.MjModel.from_xml_string(_xml())
        self.data = mj.MjData(self.model)
        self.speed = 1.0
        self.run_id = 0
        self.trace = deque(maxlen=MAX_TRACE)
        self.reset(pose)

    def reset(self, pose):
        key = POSES[pose]
        if key is None:
            self.mj.mj_resetData(self.model, self.data)
        else:
            self.mj.mj_resetDataKeyframe(self.model, self.data, self.model.key(key).id)
        self.mj.mj_forward(self.model, self.data)
        self.pose = pose
        self.initial = (self.model.qpos0 if key is None else self.model.key(key).qpos).copy()
        self.paused = True
        self.run_id += 1
        self.remainder = 0.0
        self.trace.clear()
        self.trace.append(self.sample())

    def sample(self):
        x, y, z = self.data.qpos[:3]
        return dict(t=float(self.data.time), x=float(x), y=float(y), z=float(z))

    def step(self, elapsed):
        if self.paused:
            return
        dt = self.model.opt.timestep
        count, self.remainder = divmod(self.remainder + min(elapsed, 0.1) * self.speed, dt)
        if count:
            self.mj.mj_step(self.model, self.data, nstep=int(count))
            if self.data.time < self.trace[-1]["t"]:
                # A reset from the viewer's own UI starts a new time series.
                self.trace.clear()
                self.run_id += 1
                self.trace.append(self.sample())
            if self.data.time - self.trace[-1]["t"] >= 0.0199:
                self.trace.append(self.sample())

    def apply(self, viewer, name):
        if name not in ACTIONS:
            raise ValueError("invalid_mujoco_action")
        mj = self.mj
        if name in POSES or name == "reset":
            self.reset(self.pose if name == "reset" else name)
        elif name in ("pause", "play"):
            self.paused = name == "pause"
        elif name in ("slower", "faster"):
            self.speed = max(0.125, min(4.0, self.speed * (0.5 if name == "slower" else 2.0)))
        elif name in ("side", "back"):
            viewer.cam.type = mj.mjtCamera.mjCAMERA_FIXED
            viewer.cam.fixedcamid = self.model.camera(name).id
        elif name == "top":
            viewer.cam.type = mj.mjtCamera.mjCAMERA_FREE
            viewer.cam.lookat[:] = [0.0, 0.0, 0.7]
            viewer.cam.azimuth = 90.0
            viewer.cam.elevation = -90.0
            viewer.cam.distance = 4.2
        elif name.startswith("joints_"):
            viewer.opt.flags[mj.mjtVisFlag.mjVIS_JOINT] = name.endswith("_on")
        else:
            for flag in (mj.mjtVisFlag.mjVIS_CONTACTPOINT, mj.mjtVisFlag.mjVIS_CONTACTFORCE):
                viewer.opt.flags[flag] = name.endswith("_on")

    def state(self, viewer):
        mj = self.mj
        camera = "free"
        if viewer.cam.type == mj.mjtCamera.mjCAMERA_FIXED:
            camera = self.model.camera(viewer.cam.fixedcamid).name
        elif viewer.cam.type == mj.mjtCamera.mjCAMERA_FREE and viewer.cam.elevation <= -89.9:
            camera = "top"
        flags = viewer.opt.flags
        sample = self.sample()
        return dict(
            engine="mujoco",
            model="Humanoid",
            version=mj.__version__,
            pose=self.pose,
            at_keyframe=bool((abs(self.data.qpos - self.initial) < 1e-8).all()),
            position=[sample[k] for k in "xyz"],
            time=sample["t"],
            paused=self.paused,
            speed=self.speed,
            run_id=self.run_id,
            camera=camera,
            joints=bool(flags[mj.mjtVisFlag.mjVIS_JOINT]),
            contacts=bool(
                flags[mj.mjtVisFlag.mjVIS_CONTACTPOINT] and flags[mj.mjtVisFlag.mjVIS_CONTACTFORCE]
            ),
        )


def _worker(pose):
    if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)) or pose not in POSES:
        return 2
    import mujoco.viewer

    sim = _Humanoid(pose)
    with mujoco.viewer.launch_passive(sim.model, sim.data, show_left_ui=True, show_right_ui=True) as viewer:
        with viewer.lock():
            sim.apply(viewer, "side")
        previous = monotonic()
        command = "start"
        while viewer.is_running():
            now = monotonic()
            with viewer.lock():
                sim.step(now - previous)
                if command in ACTIONS:
                    sim.apply(viewer, command)
            previous = now
            # The passive API owns its rendering loop. Between commands use
            # its cheaper state-only synchronization, without changing the UI.
            viewer.sync(state_only=command is None)
            if command:
                with viewer.lock():
                    row = dict(ok=True, action=command, **sim.state(viewer))
                    if command == "telemetry":
                        trace = list(sim.trace)
                        if trace[-1]["t"] < sim.data.time:
                            trace.append(sim.sample())
                        else:
                            trace[-1] = sim.sample()
                        row["samples"] = trace[-MAX_TRACE:]
                print(json.dumps(row, allow_nan=False, separators=(",", ":")), flush=True)
            command = None
            if select.select([sys.stdin], [], [], 0.1 if sim.paused else 1 / 30)[0]:
                line = sys.stdin.buffer.readline(32)
                if not line:
                    break
                if not line.endswith(b"\n"):
                    return 2
                command = line[:-1].decode("ascii")
                if command not in (*ACTIONS, "status", "telemetry"):
                    return 2
    return 0


def _process_path(pid):
    """The kernel's executable path is independent of app activation and Cocoa caches."""
    import ctypes

    path = ctypes.create_string_buffer(4096)
    lookup = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath
    lookup.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    lookup.restype = ctypes.c_int
    if lookup(pid, path, len(path)) <= 0:
        raise ValueError("mujoco_process_unavailable")
    return Path(os.fsdecode(path.value)).resolve()


def _window(proc, binary, bound=None):
    """Pin one visible window at startup and never substitute another window."""
    import Quartz as cg
    from .live_scope import Window

    if not proc or proc.poll() is not None:
        raise ValueError("mujoco_closed")
    if _process_path(proc.pid) != binary or os.getpgid(proc.pid) != proc.pid:
        raise ValueError("mujoco_owner_changed")
    if bound is None:
        query = cg.kCGWindowListOptionOnScreenOnly, cg.kCGNullWindowID
    else:
        query = cg.kCGWindowListOptionIncludingWindow, bound.window
    windows = [
        w
        for w in cg.CGWindowListCopyWindowInfo(*query) or ()
        if w.get("kCGWindowOwnerPID") == proc.pid
        and (bound is None or w.get("kCGWindowNumber") == bound.window)
        and w.get("kCGWindowLayer") == 0
        and w["kCGWindowBounds"]["Width"] >= 300
        and w["kCGWindowBounds"]["Height"] >= 200
    ]
    if len(windows) != 1:
        raise ValueError("mujoco_cg_window_unavailable")
    record = windows[0]
    return Window(
        pid=proc.pid, window=int(record["kCGWindowNumber"]), bundle=BUNDLE, name="MuJoCo"
    ), record["kCGWindowBounds"]


def _standard_window(root, rect, ax):
    """SCK may add a transient AXDialog to the same process. Never target it."""
    err, windows = ax.AXUIElementCopyAttributeValue(root, "AXWindows", None)
    if err or not windows:
        raise ValueError("mujoco_ax_windows_unavailable")

    def attr(node, key):
        error, value = ax.AXUIElementCopyAttributeValue(node, key, None)
        return None if error else value

    matches = []
    for target in windows:
        if (
            attr(target, "AXSubrole") != "AXStandardWindow"
            or attr(target, "AXModal")
            or attr(target, "AXMinimized")
        ):
            continue
        position = attr(target, "AXPosition")
        size = attr(target, "AXSize")
        if position is None or size is None:
            continue
        ok, origin = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
        valid, dimensions = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if not ok or not valid:
            continue
        coords = (origin.x, origin.y, dimensions.width, dimensions.height)
        if all(abs(value - rect[key]) <= 1 for key, value in zip(("X", "Y", "Width", "Height"), coords)):
            matches.append(target)
    if len(matches) != 1:
        raise ValueError("mujoco_ax_window_unmatched")
    return matches[0]


def _raise_window(window, rect, *, resize=False):
    import ApplicationServices as ax
    import Quartz as cg

    root = ax.AXUIElementCreateApplication(window.pid)
    ax.AXUIElementSetMessagingTimeout(root, 0.5)
    target = _standard_window(root, rect, ax)
    if resize:
        bounds = cg.CGDisplayBounds(cg.CGMainDisplayID()).size
        width, height = min(1180, bounds.width - 60), min(760, bounds.height - 115)
        size = ax.AXValueCreate(ax.kAXValueCGSizeType, cg.CGSizeMake(width, height))
        pos = ax.AXValueCreate(ax.kAXValueCGPointType, cg.CGPointMake((bounds.width - width) / 2, 46))
        ax.AXUIElementSetAttributeValue(target, "AXPosition", pos)
        ax.AXUIElementSetAttributeValue(target, "AXSize", size)
    ax.AXUIElementSetAttributeValue(root, "AXFrontmost", True)
    ax.AXUIElementPerformAction(target, "AXRaise")
    for _ in range(20):
        err, active = ax.AXUIElementCopyAttributeValue(root, "AXFrontmost", None)
        code, focused = ax.AXUIElementCopyAttributeValue(root, "AXFocusedWindow", None)
        if not err and active and not code and focused == target:
            return
        sleep(0.04)
    raise ValueError("mujoco_focus_failed")


class MuJoCoNative:
    actions = ACTIONS

    def __init__(self):
        self.proc = self._window = self._temp = self._executable = None
        self._lock = RLock()

    @property
    def root_pid(self):
        return self.proc.pid if self.proc else None

    def _response(self, action, timeout=4):
        end = monotonic() + timeout
        data = bytearray()
        while len(data) < 131072:
            remaining = end - monotonic()
            if remaining <= 0 or not select.select([self.proc.stdout], [], [], remaining)[0]:
                raise ValueError("mujoco_timeout")
            chunk = os.read(self.proc.stdout.fileno(), 16384)
            if not chunk:
                raise ValueError("mujoco_closed")
            data.extend(chunk)
            if data.endswith(b"\n"):
                break
        try:
            row = json.loads(data)
        except (ValueError, RecursionError):
            raise ValueError("mujoco_invalid_reply") from None
        if (
            not isinstance(row, dict)
            or row.get("action") != action
            or row.get("ok") is not True
            or row.get("engine") != "mujoco"
            or row.get("model") != "Humanoid"
            or row.get("version") != VERSION
            or type(row.get("pose")) is not str
            or row["pose"] not in POSES
            or any(
                type(row.get(key)) is not bool for key in ("paused", "at_keyframe", "joints", "contacts")
            )
            or type(row.get("run_id")) is not int
            or row["run_id"] < 1
            or row.get("camera") not in (*CAMERAS, "free", "egocentric")
            or type(row.get("speed")) not in (float, int)
            or not 0.125 <= row["speed"] <= 4.0
            or type(row.get("time")) not in (float, int)
            or not 0 <= row["time"] < math.inf
            or not isinstance(row.get("position"), list)
            or len(row["position"]) != 3
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in row["position"])
        ):
            raise ValueError("mujoco_invalid_reply")
        return row

    def start(self, pose=None, *, timeout=20, before_effect=None):
        with self._lock:
            if self.proc:
                raise ValueError("mujoco_already_open")
            if pose is None:
                pose = secrets.choice(("squat", "one_leg"))
            if not isinstance(pose, str) or pose not in POSES:
                raise ValueError("invalid_mujoco_pose")
            self._executable = _binary()
            _xml()
            self._temp = TemporaryDirectory(prefix="skydive-mujoco-", ignore_cleanup_errors=True)
            home = self._temp.name
            try:
                if before_effect:
                    before_effect()
                self.proc = subprocess.Popen(
                    [LAUNCHER, "-I", "-B", Path(__file__).resolve(), "--worker", pose],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                    cwd=home,
                    start_new_session=True,
                    env=dict(
                        HOME=home,
                        CFFIXED_USER_HOME=home,
                        TMPDIR=home + "/",
                        PATH="/usr/bin:/bin:/usr/sbin:/sbin",
                    ),
                )
                ready = self._response("start", timeout)
                # The viewer handle may be ready a few ticks before Cocoa
                # publishes its window to CoreGraphics and Accessibility.
                deadline = monotonic() + 2
                while True:
                    try:
                        self._focus(resize=True)
                        break
                    except ValueError as exc:
                        if (
                            str(exc)
                            not in (
                                "mujoco_cg_window_unavailable",
                                "mujoco_ax_windows_unavailable",
                                "mujoco_ax_window_unmatched",
                            )
                            or monotonic() >= deadline
                        ):
                            raise
                        sleep(0.05)
                return dict(ready, **self._dimensions())
            except BaseException:
                self.close()
                raise

    def window(self):
        with self._lock:
            actual, _ = _window(self.proc, self._executable, self._window)
            if self._window and actual != self._window:
                raise ValueError("mujoco_owner_changed")
            self._window = actual
            return actual

    def _dimensions(self):
        window, rect = _window(self.proc, self._executable, self._window)
        if self._window != window:
            raise ValueError("mujoco_owner_changed")
        return dict(width=int(rect["Width"]), height=int(rect["Height"]))

    def _request(self, command):
        self.window()
        try:
            self.proc.stdin.write((command + "\n").encode("ascii"))
            return self._response(command)
        except (OSError, ValueError):
            # Never let a delayed reply acknowledge a different interaction.
            self.close()
            raise

    def status(self):
        with self._lock:
            return self._request("status")

    def action(self, name):
        if type(name) is not str or name not in ACTIONS:
            raise ValueError("invalid_mujoco_action")
        with self._lock:
            before = self.status()
            result = self._request(name)
            if name in ("pause", "play"):
                ack_time = result["time"]
                sleep(0.12)
                result = dict(self.status(), action=name)
                valid = result["paused"] == (name == "pause") and (
                    result["time"] > ack_time if name == "play" else result["time"] == ack_time
                )
            elif name in ("reset", *POSES):
                valid = (
                    result["at_keyframe"]
                    and result["time"] == 0
                    and result["paused"]
                    and result["run_id"] > before["run_id"]
                    and result["pose"] == (before["pose"] if name == "reset" else name)
                )
            elif name in CAMERAS:
                valid = result["camera"] == name
            elif name in ("slower", "faster"):
                valid = (
                    result["speed"] < before["speed"]
                    if name == "slower"
                    else result["speed"] > before["speed"]
                )
            else:
                flag, value = name.split("_")
                valid = result[flag] == (value == "on")
            if not valid:
                raise ValueError("mujoco_action_unconfirmed")
            return result

    def focus(self):
        with self._lock:
            self._focus()
            return dict(self.status(), action="focus", **self._dimensions())

    def _focus(self, *, resize=False):
        binding = self.window()
        actual, rect = _window(self.proc, self._executable, binding)
        if actual != binding:
            raise ValueError("mujoco_owner_changed")
        _raise_window(binding, rect, resize=resize)

    def telemetry(self):
        with self._lock:
            reply = self._request("telemetry")
            rows = reply.get("samples")
            if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TRACE:
                raise ValueError("mujoco_invalid_telemetry")
            previous = -1.0
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"t", "x", "y", "z"}
                    or any(type(v) not in (float, int) or not math.isfinite(v) for v in row.values())
                    or row["t"] < 0
                    or not previous < row["t"] <= reply["time"]
                ):
                    raise ValueError("mujoco_invalid_telemetry")
                previous = row["t"]
            if previous != reply["time"] or [rows[-1][k] for k in "xyz"] != reply["position"]:
                raise ValueError("mujoco_invalid_telemetry")
            return rows

    def close(self):
        with self._lock:
            proc = self.proc
            if proc:
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                proc.stdout.close()
            if self._temp:
                self._temp.cleanup()
            self.proc = self._window = self._temp = None
            return dict(ok=True, action="close", closed=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--prepare"]:
        print(json.dumps(prepare()))
        raise SystemExit(0)
    if sys.argv[1:2] != ["--worker"] or len(sys.argv) != 3:
        raise SystemExit(2)
    raise SystemExit(_worker(sys.argv[2]))
