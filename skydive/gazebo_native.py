"""Run the official Gazebo Sim 8 Qt GUI, server and transport client on macOS.

The isolated conda interpreter runs this file as the transport client. The
desktop interpreter owns every process and verifies the Qt window separately.
"""

from collections import deque
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Lock, RLock, Thread
from time import monotonic, sleep

BASE = Path(__file__).resolve().parents[1] / ".build/gz-real"
PREFIX = BASE / "env"
SHARE = PREFIX / "share/gz/gz-sim8"
WORLD = SHARE / "worlds/pendulum_links.sdf"
CONFIG = SHARE / "gui/gui.config"
SANDBOX = Path("/usr/bin/sandbox-exec")
RUBY = PREFIX / "bin/ruby"
PYTHON = PREFIX / "bin/python"
GZ = PREFIX / "bin/gz"
ACTIONS = ("play", "pause", "reset", "step")
TOPIC = "/world/double_pendulum"
STEP = 100
FIXTURES = {
    WORLD: "f430b91db05dda7f41b695b99b50abb0a5826dfb43a540f715fc21e2a2450d74",
    CONFIG: "2b2502d7826d50762b96cda492c8d884b9aa578b9a1365f9a9a8dd887b9c35de",
}


def installed():
    try:
        return (
            sys.platform == "darwin"
            and PREFIX.resolve() == PREFIX
            and SANDBOX.is_file()
            and all(
                p.is_file() and os.access(p, os.X_OK) and p.resolve().is_relative_to(PREFIX)
                for p in (GZ, RUBY, PYTHON)
            )
            and all(
                p.resolve() == p
                and p.stat().st_size < 65536
                and sha256(p.read_bytes()).hexdigest() == digest
                for p, digest in FIXTURES.items()
            )
        )
    except (OSError, ValueError):
        return False


def _isolated(home):
    # Restrict discovery to loopback, two ephemeral UDP ports and a private partition.
    first = 49152 + secrets.randbelow(8192) * 2
    policy = (
        '(version 1)(allow default)(deny network-outbound (remote ip "*:*"))'
        '(allow network-outbound (remote ip "localhost:*"))'
        f'(allow network-outbound (remote udp "*:{first}")(remote udp "*:{first + 1}"))'
    )
    env = dict(
        PATH=f"{PREFIX}/bin:/usr/bin:/bin",
        HOME=home,
        CFFIXED_USER_HOME=home,
        TMPDIR=home + "/",
        XDG_CONFIG_HOME=home,
        XDG_CACHE_HOME=home,
        LANG="en_US.UTF-8",
        GZ_IP="127.0.0.1",
        GZ_PARTITION="skydive-" + secrets.token_hex(16),
        GZ_DISCOVERY_MSG_PORT=str(first),
        GZ_DISCOVERY_SRV_PORT=str(first + 1),
        GZ_CONFIG_PATH=str(PREFIX / "share/gz"),
        GZ_SIM_RESOURCE_PATH=str(WORLD.parent),
        OGRE_RESOURCE_PATH=str(PREFIX / "lib/OGRE"),
        OGRE2_RESOURCE_PATH=str(PREFIX / "lib/OGRE-Next"),
        QT_PLUGIN_PATH=str(PREFIX / "plugins"),
        QML2_IMPORT_PATH=str(PREFIX / "qml"),
    )
    return [SANDBOX, "-p", policy], env


def _transport():
    """Private pipe bridge. All message types, topics and requests are fixed."""
    if (
        not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1))
        or os.environ.get("GZ_IP") != "127.0.0.1"
        or not os.environ.get("GZ_PARTITION", "").startswith("skydive-")
    ):
        return 2
    from gz.transport13 import Node
    from gz.msgs10.boolean_pb2 import Boolean
    from gz.msgs10.pose_pb2 import Pose
    from gz.msgs10.pose_v_pb2 import Pose_V
    from gz.msgs10.world_control_pb2 import WorldControl
    from gz.msgs10.world_reset_pb2 import WorldReset
    from gz.msgs10.world_stats_pb2 import WorldStatistics

    output = Lock()

    def emit(*fields):
        with output:
            print(json.dumps(fields, allow_nan=False), flush=True)

    def seconds(stamp):
        return stamp.sec + stamp.nsec / 1e9

    def pose(msg):
        for item in msg.pose:
            if item.name == "lower_link":
                p = item.position
                emit("pose", seconds(msg.header.stamp), p.x, p.y, p.z)
                break

    def stats(msg):
        emit("stats", monotonic(), msg.paused, msg.iterations, seconds(msg.sim_time))

    def camera(msg):
        nonlocal rendered
        if not rendered and msg.HasField("position"):
            rendered = True
            emit("camera")

    rendered = False
    node = Node()
    node.subscribe(WorldStatistics, TOPIC + "/stats", stats)
    node.subscribe(Pose_V, TOPIC + "/dynamic_pose/info", pose)
    node.subscribe(Pose, "/gui/camera/pose", camera)
    controls = dict(
        play=WorldControl(pause=False),
        pause=WorldControl(pause=True),
        reset=WorldControl(pause=True, reset=WorldReset(all=True)),
        step=WorldControl(pause=True, multi_step=STEP),
    )
    for seq, command in enumerate(sys.stdin, start=1):
        if not command.endswith("\n") or command[:-1] not in controls:
            return 2
        sent, reply = node.request(TOPIC + "/control", controls[command[:-1]], WorldControl, Boolean, 2000)
        emit("ack", seq, bool(sent and reply.data))
    return 0


def _window(proc):
    import Quartz as cg
    from .live_scope import Window

    if not proc or proc.poll() is not None or os.getpgid(proc.pid) != proc.pid:
        raise ValueError("gazebo_closed")
    # The CLI is hosted by Ruby, without an app bundle. Exclude Ogre's auxiliary surface.
    rows = [
        row
        for row in cg.CGWindowListCopyWindowInfo(cg.kCGWindowListOptionOnScreenOnly, 0)
        if row.get("kCGWindowOwnerPID") == proc.pid
        and row.get("kCGWindowLayer") == 0
        and row.get("kCGWindowName") == "Gazebo Sim"
        and row["kCGWindowBounds"]["Width"] >= 300
        and row["kCGWindowBounds"]["Height"] >= 200
    ]
    if len(rows) != 1:
        raise ValueError("gazebo_window_unavailable")
    return Window(proc.pid, int(rows[0]["kCGWindowNumber"]), "org.gazebosim.Sim", "Gazebo Sim")


def _raise_window(window):
    import ApplicationServices as ax

    root = ax.AXUIElementCreateApplication(window.pid)
    ax.AXUIElementSetMessagingTimeout(root, 0.5)

    def read(element, attribute):
        err, value = ax.AXUIElementCopyAttributeValue(element, attribute, None)
        return None if err else value

    targets = [w for w in read(root, "AXWindows") or () if read(w, "AXTitle") == window.name]
    if len(targets) != 1:
        raise ValueError("gazebo_window_unavailable")
    ax.AXUIElementSetAttributeValue(root, "AXFrontmost", True)
    ax.AXUIElementPerformAction(targets[0], "AXRaise")
    for _ in range(25):
        if read(root, "AXFrontmost") and read(root, "AXFocusedWindow") == targets[0]:
            return
        sleep(0.04)
    raise ValueError("gazebo_focus_failed")


def _confirmed(name, before, previous, state):
    """Two successive statistics after acknowledgement must agree on the effect."""
    if name == "play":
        return (
            not previous["paused"]
            and not state["paused"]
            and state["iterations"] > previous["iterations"] >= before["iterations"]
            and state["time"] > previous["time"] >= before["time"]
        )
    if not state["paused"] or state != previous:
        return False
    if name == "reset":
        return state["iterations"] == 0 and state["time"] == 0
    if name == "step":
        return state["iterations"] == before["iterations"] + STEP and state["time"] > before["time"]
    return name == "pause" and state["iterations"] >= before["iterations"]


class GazeboNative:
    actions = ACTIONS

    def __init__(self):
        self._lock = RLock()
        self._updates = Condition()
        self._procs = []
        self._temp = self._reader = self._gui = self._client = self._binding = None
        self._trace = deque(maxlen=601)
        self._state = self._ack = None
        self._serial = self._stamp = self._sequence = 0
        self._rendered = self._failed = False

    @property
    def root_pid(self):
        return self._gui.pid if self._gui else None

    def _receive(self, data):
        tag, *values = data
        if tag == "pose":
            t, x, y, z = values
            if t < 0 or not all(math.isfinite(v) for v in values):
                raise ValueError("gazebo_invalid_pose")
            if self._trace and t < self._trace[-1]["t"]:
                self._trace.clear()
            if not self._trace or t > self._trace[-1]["t"]:
                self._trace.append(dict(t=t, x=x, y=y, z=z))
        elif tag == "stats":
            stamp, paused, iterations, clock = values
            if (
                type(paused) is not bool
                or type(iterations) is not int
                or iterations < 0
                or not 0 <= clock < math.inf
                or not self._stamp <= stamp <= monotonic()
            ):
                raise ValueError("gazebo_invalid_stats")
            # A reset can be reported by /stats before the first position arrives.
            if self._state and clock < self._state["time"] and self._trace and self._trace[-1]["t"] > clock:
                self._trace.clear()
            self._stamp = stamp
            self._serial += 1
            self._state = dict(paused=paused, iterations=iterations, time=clock)
        elif tag == "camera":
            self._rendered = True
        elif tag == "ack":
            seq, ok = values
            if type(seq) is not int or seq != self._sequence or ok is not True or self._ack:
                raise ValueError("gazebo_unconfirmed")
            self._ack = (seq, self._serial)
        else:
            raise ValueError("gazebo_invalid_reply")

    def _read(self, pipe):
        try:
            for line in pipe:
                with self._updates:
                    self._receive(json.loads(line))
                    self._updates.notify_all()
        except (OSError, TypeError, ValueError):
            pass
        finally:
            with self._updates:
                self._failed = True
                self._updates.notify_all()

    def _healthy(self):
        if self._failed or len(self._procs) != 3 or any(p.poll() is not None for p in self._procs):
            raise ValueError("gazebo_closed")

    def start(self, *, timeout=70, before_effect=None):
        with self._lock:
            if self._temp:
                raise ValueError("gazebo_already_open")
            if not installed():
                raise ValueError("gazebo_unavailable")
            deadline = monotonic() + timeout
            self._temp = TemporaryDirectory(prefix="run-", dir=BASE, ignore_cleanup_errors=True)
            try:
                home = self._temp.name
                prefix, env = _isolated(home)

                def launch(args, *, pipe=False):
                    if before_effect:
                        before_effect()
                    stream = subprocess.PIPE if pipe else subprocess.DEVNULL
                    proc = subprocess.Popen(
                        prefix + args,
                        cwd=home,
                        env=env,
                        stdin=stream,
                        stdout=stream,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    self._procs.append(proc)
                    return proc

                cli = [RUBY, GZ, "sim"]
                launch(cli + ["-s", "-r", WORLD])
                self._client = launch(
                    [PYTHON, "-I", "-B", "-u", Path(__file__).resolve(), "--transport"], pipe=True
                )
                self._reader = Thread(target=self._read, args=(self._client.stdout,), daemon=True)
                self._reader.start()
                self._gui = launch(
                    cli + ["-g", "--render-engine-gui-api-backend", "metal", "--gui-config", CONFIG]
                )
                while monotonic() < deadline:
                    self._healthy()
                    with self._updates:
                        if (
                            self._rendered
                            and self._state
                            and self._trace
                            and self._trace[-1]["t"] - self._trace[0]["t"] >= 1.0
                        ):
                            break
                        self._updates.wait(0.1)
                else:
                    raise ValueError("gazebo_start_timeout")
                # Metal and WindowServer can become ready in either order.
                while True:
                    try:
                        self._binding = _window(self._gui)
                        break
                    except ValueError as exc:
                        if str(exc) != "gazebo_window_unavailable" or monotonic() >= deadline:
                            raise
                        self._healthy()
                        sleep(0.1)
                return dict(self.status(), action="start")
            except BaseException:
                self.close()
                raise

    def window(self):
        with self._lock:
            self._healthy()
            if not self._binding or _window(self._gui) != self._binding:
                raise ValueError("gazebo_owner_changed")
            return self._binding

    def focus(self):
        with self._lock:
            _raise_window(self.window())
            return dict(self.status(), action="focus")

    def status(self):
        with self._lock:
            self.window()
            with self._updates:
                if not self._state or monotonic() - self._stamp > 1.5:
                    raise ValueError("gazebo_stale_stats")
                return dict(
                    ok=True,
                    engine="gazebo",
                    world="double_pendulum",
                    action="status",
                    sim_time=self._state["time"],
                    **self._state,
                )

    @property
    def samples(self):
        with self._lock:
            self.status()
            with self._updates:
                return [p.copy() for p in self._trace]

    def _control(self, name):
        self.status()
        deadline = monotonic() + 4
        with self._updates:
            before = self._state
            self._sequence += 1
            self._ack = previous = None
            self._client.stdin.write((name + "\n").encode("ascii"))
            self._client.stdin.flush()
            serial = self._serial
            while monotonic() < deadline:
                self._healthy()
                if self._ack and self._serial > max(serial, self._ack[1]):
                    serial = self._serial
                    if previous and _confirmed(name, before, previous, self._state):
                        confirmed = self._state
                        break
                    previous = self._state
                self._updates.wait(0.1)
            else:
                raise ValueError("gazebo_action_unconfirmed")
        # Recheck the window and freshness without returning a later, unrelated state.
        self.status()
        return dict(
            ok=True,
            engine="gazebo",
            world="double_pendulum",
            action=name,
            verified=True,
            sim_time=confirmed["time"],
            **confirmed,
        )

    def action(self, name):
        if type(name) is not str or name not in ACTIONS:
            raise ValueError("invalid_gazebo_action")
        with self._lock:
            try:
                if name in ("step", "reset") and not self.status()["paused"]:
                    self._control("pause")
                return self._control(name)
            except (OSError, ValueError):
                # A late acknowledgement must never carry over into the next command.
                self.close()
                raise

    def close(self):
        with self._lock:
            owned = list(reversed(self._procs))
            for proc in owned:
                if proc.poll() is None:
                    proc.terminate()
            for proc in owned:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                if proc.stdin:
                    proc.stdin.close()
            if self._reader and self._reader.is_alive():
                self._reader.join(timeout=1)
            if self._client:
                self._client.stdout.close()
            if self._temp:
                self._temp.cleanup()
            self._procs.clear()
            self._temp = self._reader = self._gui = self._client = self._binding = None
            self._trace.clear()
            self._state = self._ack = None
            self._serial = self._stamp = self._sequence = 0
            self._rendered = self._failed = False
            return dict(ok=True, closed=True)


if __name__ == "__main__":
    os._exit(_transport() if sys.argv[1:] == ["--transport"] else 2)
