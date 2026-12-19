"""Isolated interactive MuJoCo / Gazebo Physics renderer. Only a parent pipe can drive it."""

import argparse
from collections import deque
import json
import os
from pathlib import Path
import queue
import secrets
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

COLORS = {"red": (0.95, 0.045, 0.035), "blue": (0.055, 0.25, 1.0), "green": (0.05, 0.88, 0.23)}
WIDTH, HEIGHT = 768, 480
FPS = 6
COMMANDS = (
    "pause",
    "play",
    "reset",
    "slower",
    "faster",
    "gravity_down",
    "gravity_up",
    "height_down",
    "height_up",
    "side",
    "top",
    "trail_off",
    "trail_red",
    "trail_blue",
    "trail_green",
    "marker_ball",
    "marker_box",
    "marker_off",
    "target_left",
    "target_right",
)
SCENE = """<mujoco model="Flight lab">
<option timestep="0.002" gravity="0 0 -9.81"/>
<visual><headlight ambient=".56 .56 .56" diffuse=".68 .68 .68" specular=".18 .18 .18"/>
<quality shadowsize="1024" offsamples="2"/><rgba haze=".08 .11 .15 1"/></visual>
<asset>
 <texture name="grid" type="2d" builtin="checker" rgb1=".17 .23 .29" rgb2=".21 .28 .36" width="256" height="256"/>
 <material name="ground" texture="grid" texrepeat="1 1" texuniform="true" reflectance=".08"/>
</asset>
<worldbody>
<light pos="-2 -1 5" dir=".3 .2 -1" diffuse=".55 .55 .55" directional="true"/>
<geom type="plane" size="12 8 .1" material="ground"/>
<geom type="box" pos="0 2.5 2.25" size="10 .02 2.25" rgba=".095 .15 .21 1" contype="0" conaffinity="0"/>
<body name="payload" pos="-2 0 1.5"><freejoint/><geom type="sphere" size=".26" mass="1"/></body>
</worldbody></mujoco>"""


class Physics:
    def __init__(self, engine, *, direction=1):
        self.direction = direction
        self.target = "off"
        import mujoco as mj

        self.engine = engine
        self.colour = secrets.choice(tuple(COLORS))
        self.shape = "ball" if engine == "gazebo" else secrets.choice(("ball", "box"))
        xml = SCENE
        if self.shape == "box":
            xml = xml.replace('type="sphere" size=".26"', 'type="box" size=".235 .235 .235"')
        if engine == "gazebo":
            from skydive.gazebo_lab import RADIUS

            xml = xml.replace('size=".26"', f'size="{RADIUS}"')
        self.m = mj.MjModel.from_xml_string(xml)
        self.m.geom_rgba[-1, :3] = COLORS[self.colour]
        self.d = mj.MjData(self.m)
        self.gravity = 9.81
        self.height = 1.5
        self.speed = 1.0
        self.paused = False
        self.camera = "side"
        self.trail = self.marker = "off"
        self.line = deque(maxlen=100)
        self.gazebo = []
        self.run_id = 0
        self.reset(rebuild=True)

    def reset(self, *, rebuild=False):
        import mujoco as mj

        if self.engine == "gazebo" and rebuild:
            from skydive.gazebo_lab import simulate

            self.gazebo = simulate(
                seconds=2.0,
                fps=60,
                height=self.height,
                gravity=self.gravity,
                x0=-2.0 * self.direction,
                velocity=4.0 * self.direction,
            )
        self.run_id += 1
        self.m.opt.gravity[2] = -self.gravity
        mj.mj_resetData(self.m, self.d)
        self.d.qpos[0] = -2.0 * self.direction
        self.d.qpos[2] = self.height
        self.d.qvel[0] = 3.4 * self.direction
        self.d.qvel[2] = 3.1
        self.line.clear()
        self.clock = 0.0
        mj.mj_forward(self.m, self.d)

    def step(self, dt):
        import mujoco as mj

        if self.paused:
            return
        self.clock += dt * self.speed
        if self.clock > 1.32:
            self.reset()
        if self.engine == "gazebo":
            row = self.gazebo[min(int(self.clock * 60), len(self.gazebo) - 1)]
            self.d.qpos[:3] = row["x"], row["y"], row["z"]
            self.d.time = row["t"]
            mj.mj_forward(self.m, self.d)
        else:
            while self.d.time < self.clock:
                mj.mj_step(self.m, self.d)
        self.line.append(self.d.qpos[:3].copy())

    def telemetry(self):
        import mujoco as mj

        if self.engine == "gazebo":
            return self.gazebo
        recorded = []
        data = mj.MjData(self.m)
        data.qpos[0] = -2.0 * self.direction
        data.qpos[2] = self.height
        data.qvel[0], data.qvel[2] = 3.4 * self.direction, 3.1
        for _ in range(100):
            recorded.append(
                dict(
                    t=float(data.time), x=float(data.qpos[0]), y=float(data.qpos[1]), z=float(data.qpos[2])
                )
            )
            mj.mj_step(self.m, data, nstep=8)
        return recorded

    def apply(self, op):
        if op not in COMMANDS:
            raise ValueError("unknown_sim_command")
        if op in ("pause", "play"):
            self.paused = op == "pause"
        elif op in ("slower", "faster"):
            self.speed = max(0.125, min(4.0, self.speed * (0.5 if op == "slower" else 2.0)))
        elif op in ("side", "top"):
            self.camera = op
        elif op.startswith(("marker_", "trail_", "target_")):
            key, value = op.split("_")
            setattr(self, key, value)
        else:
            if op.startswith("height_"):
                self.height = max(0.5, min(2.5, self.height + (0.5 if op.endswith("up") else -0.5)))
            if op.startswith("gravity_"):
                self.gravity = max(3.0, min(18.0, self.gravity + (2.0 if op.endswith("up") else -2.0)))
            self.reset(rebuild=op != "reset")

    def state(self):
        return dict(
            engine=self.engine,
            direction=self.direction,
            target=self.target,
            colour=self.colour,
            shape=self.shape,
            paused=self.paused,
            height=self.height,
            gravity=self.gravity,
            camera=self.camera,
            speed=self.speed,
            trail=self.trail,
            marker=self.marker,
            run_id=self.run_id,
        )


def display(engine, agent):
    import glfw
    import mujoco as mj
    import numpy as np

    if not glfw.init():
        raise RuntimeError("glfw_unavailable")
    glfw.window_hint(glfw.RESIZABLE, glfw.FALSE)
    if hasattr(glfw, "COCOA_RETINA_FRAMEBUFFER"):
        glfw.window_hint(glfw.COCOA_RETINA_FRAMEBUFFER, glfw.TRUE)
    title = "MuJoCo" if engine == "mujoco" else "Gazebo Physics"
    win = glfw.create_window(WIDTH, HEIGHT, title + "  /  Skydive Flight Lab", None, None)
    if not win:
        raise RuntimeError("glfw_unavailable")
    glfw.make_context_current(win)
    glfw.swap_interval(0)
    glfw.poll_events()
    w, h = glfw.get_framebuffer_size(win)
    scale = w // WIDTH
    if scale not in (1, 2, 3) or (w, h) != (scale * WIDTH, scale * HEIGHT):
        raise RuntimeError("frame_format")
    sim = Physics(engine, direction=secrets.choice((-1, 1)))
    camera = mj.MjvCamera()
    camera.lookat[:] = [0, 0, 1.32]
    camera.distance = 5.5
    camera.azimuth = 90.0
    opt = mj.MjvOption()
    scene = mj.MjvScene(sim.m, maxgeom=300)
    ctx = mj.MjrContext(
        sim.m, mj.mjtFontScale.mjFONTSCALE_150 if scale == 1 else mj.mjtFontScale.mjFONTSCALE_300
    )
    viewport = mj.MjrRect(0, 0, w, h)
    frame = np.empty((h, w, 3), dtype=np.uint8)
    out = sys.stdout.buffer
    commands = queue.Queue(maxsize=16)

    def receive():
        for line in sys.stdin:
            commands.put(line.strip())
        commands.put("quit")

    threading.Thread(target=receive, daemon=True).start()
    shortcuts = {
        glfw.KEY_R: "reset",
        glfw.KEY_UP: "faster",
        glfw.KEY_DOWN: "slower",
        glfw.KEY_T: "top",
        glfw.KEY_S: "side",
        glfw.KEY_ESCAPE: "quit",
    }

    def key(_, k, code, event, mods):
        if event == glfw.PRESS and not commands.full():
            if k == glfw.KEY_SPACE:
                commands.put("play" if sim.paused else "pause")
            elif k in shortcuts:
                commands.put(shortcuts[k])

    glfw.set_key_callback(win, key)

    def extra(kind, pos, size, colour):
        geom = scene.geoms[scene.ngeom]
        mj.mjv_initGeom(
            geom,
            kind,
            np.full(3, size),
            np.array(pos, dtype=float),
            np.eye(3).ravel(),
            np.array(colour, dtype=np.float32),
        )
        scene.ngeom += 1

    def label(x, y, w, h, text, bg, fg):
        mj.mjr_label(
            mj.MjrRect(x * scale, y * scale, w * scale, h * scale),
            mj.mjtFont.mjFONT_NORMAL,
            text,
            *bg,
            1.0,
            *fg,
            ctx,
        )

    last = sent = time.monotonic()
    serial = ack = 0
    state = None
    command = "ready"
    try:
        while not glfw.window_should_close(win):
            glfw.poll_events()
            if tuple(glfw.get_framebuffer_size(win)) != (w, h):
                raise RuntimeError("frame_format")
            now = time.monotonic()
            if not commands.empty():
                line = commands.get()
                if line == "quit":
                    break
                i, sep, op = line.partition(":")
                if not sep:
                    op = line
                else:
                    ack = int(i)
                if op == "focus":
                    glfw.restore_window(win)
                    glfw.focus_window(win)
                elif op != "sample":
                    sim.apply(op)
                state = sim.telemetry() if op == "sample" else None
                command = op
            sim.step(min(now - last, 0.1))
            last = now
            camera.elevation = -89.5 if sim.camera == "top" else -9.0
            mj.mjv_updateScene(sim.m, sim.d, opt, None, camera, mj.mjtCatBit.mjCAT_ALL, scene)
            if sim.trail != "off":
                for xyz in list(sim.line)[::2]:
                    extra(mj.mjtGeom.mjGEOM_SPHERE, xyz, 0.048, (*COLORS[sim.trail], 0.82))
            if sim.marker != "off":
                kind = mj.mjtGeom.mjGEOM_SPHERE if sim.marker == "ball" else mj.mjtGeom.mjGEOM_BOX
                extra(kind, [1.96, 0.0, 0.25], 0.22, (1.0, 0.75, 0.3, 0.5))
            if sim.target != "off":
                xyz = [2.0 if sim.target == "right" else -2.0, 0.0, 0.018]
                geom = scene.geoms[scene.ngeom]
                mj.mjv_initGeom(
                    geom,
                    mj.mjtGeom.mjGEOM_CYLINDER,
                    np.array([0.52, 0.018, 0.0]),
                    np.array(xyz),
                    np.eye(3).ravel(),
                    np.array([1.0, 0.67, 0.2, 1.0], dtype=np.float32),
                )
                scene.ngeom += 1
            mj.mjr_render(viewport, scene, ctx)
            ink = (0.035, 0.085, 0.13)
            white = (0.94, 0.96, 1.0)
            mint = (0.37, 0.94, 0.8)
            label(0, 426, 230, 54, title, ink, white)
            label(
                230,
                426,
                376,
                54,
                ("PAUSED" if sim.paused else "LIVE") + "   /   " + str(sim.speed) + "x",
                ink,
                mint,
            )
            label(606, 426, 162, 54, agent, (0.07, 0.2, 0.26), mint)
            label(0, 0, 245, 44, f"g   {sim.gravity:.2f} m/s2", ink, white)
            label(245, 0, 225, 44, f"Height   {sim.height:.1f} m", ink, white)
            label(470, 0, 298, 44, "Trail   " + sim.trail + "   /   " + sim.camera, ink, white)
            if now - sent >= 1 / FPS - 0.004 or command:
                mj.mjr_readPixels(frame, None, viewport, ctx)
                # Check the full HUD in the rendered surface, never infer the payload.
                # Retina backing-size mismatches used to clip three quadrants.
                if (
                    not frame[h - 5 * scale, w - 5 * scale].any()
                    or not frame[5 * scale, w - 5 * scale].any()
                ):
                    raise RuntimeError("frame_format")
                pixels = frame[::-scale, ::scale].tobytes()
                serial += 1
                sent = now
                row = dict(
                    n=serial,
                    ts=time.monotonic(),
                    ack=ack,
                    focus=bool(glfw.get_window_attrib(win, glfw.FOCUSED)),
                    state=sim.state(),
                    pos=sim.d.qpos[:3].tolist(),
                )
                if state:
                    row["samples"] = state
                glfw.swap_buffers(win)
                out.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
                out.write(pixels)
                out.flush()
                command = ""
                state = None
            else:
                glfw.swap_buffers(win)
            time.sleep(max(0, 1 / 18 - (time.monotonic() - now)))
    finally:
        ctx.free()
        glfw.destroy_window(win)
        glfw.terminate()


if __name__ == "__main__":
    import stat

    parser = argparse.ArgumentParser()
    parser.add_argument("engine", choices=("mujoco", "gazebo"))
    parser.add_argument("agent")
    args = parser.parse_args()
    if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        raise SystemExit(2)
    try:
        display(args.engine, args.agent[:12])
    except BrokenPipeError:
        pass
