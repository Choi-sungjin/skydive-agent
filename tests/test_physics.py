"""CPU-only dynamics and synthetic in-memory renderer packets. No display or GPU."""

from importlib.util import find_spec
from io import BytesIO
import json
import subprocess
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import gazebo_lab, physics, physics_view


class ProcessTests(TestCase):
    def test_only_supported_engine_and_operations(self):
        for bad in ("ros", "hardware", "", "/tmp/external"):
            with self.assertRaisesRegex(ValueError, "invalid_engine"):
                physics.PhysicsWindow(bad, "tester")
        view = physics.PhysicsWindow("mujoco", "tester")
        view.proc = Mock()
        for bad in ("quit", "play\n2:reset", "start", "open", "custom", 12):
            with self.assertRaisesRegex(ValueError, "invalid_sim_command"):
                view.command(bad)
        view.proc.stdin.write.assert_not_called()

    def test_isolated_process_and_reaping_on_start_failure(self):
        window = physics.PhysicsWindow("gazebo", "tester")
        with (
            patch.object(physics, "Thread"),
            patch.object(physics.subprocess, "Popen") as launch,
            patch.object(window, "wait_for", side_effect=ValueError("simulator_timeout")),
        ):
            process = launch.return_value
            process.wait.side_effect = [
                subprocess.TimeoutExpired("fake", 2),
                subprocess.TimeoutExpired("fake", 1),
                0,
            ]
            with self.assertRaisesRegex(ValueError, "simulator_timeout"):
                window.start()
            args, opts = launch.call_args.args[0], launch.call_args.kwargs
            self.assertIn("-I", args)
            self.assertIn("gazebo", args)
            self.assertTrue(opts["start_new_session"])
            self.assertEqual(set(opts["env"]), {"PATH", "HOME"})
            self.assertEqual(opts["stdin"], subprocess.PIPE)
            self.assertEqual(opts["stdout"], subprocess.PIPE)
            process.terminate.assert_called_once()
            process.kill.assert_called_once()
            self.assertTrue(window.closed)
            self.assertIsNone(window.proc)
            window.close()

    def test_command_rejects_unchanged_state_and_matches_serial(self):
        window = physics.PhysicsWindow("gazebo", "tester")
        window.proc = Mock()
        state = dict(paused=False)
        window.frames.append((dict(state=state), None))
        response = dict(state=dict(paused=True))
        window.proc.stdin.flush.side_effect = lambda: setattr(window, "reply", response)
        self.assertEqual(window.command("pause"), response["state"])
        window.proc.stdin.write.assert_called_once_with(b"1:pause\n")
        response["state"] = state
        with self.assertRaisesRegex(ValueError, "simulator_unchanged"):
            window.command("pause")
        self.assertEqual(window.serial, 2)


@skipUnless(find_spec("numpy"), "numpy required")
class StreamTests(TestCase):
    def setUp(self):
        import numpy as np

        self.stop = Event()
        self.view = physics.PhysicsWindow("mujoco", "tester")
        for i in range(3):
            pixels = np.full((physics.HEIGHT, physics.WIDTH, 3), [10 + i, 20, 30], dtype=np.uint8)
            self.view.frames.append(
                (
                    dict(
                        n=10 + i,
                        ts=9.6 + i * 0.15,
                        pos=[i, 0, 1],
                        state={"engine": "mujoco"},
                        ack=0,
                        focus=True,
                    ),
                    pixels,
                )
            )
        clock = patch.object(physics, "monotonic", return_value=10)
        self.addCleanup(clock.stop)
        clock.start()

    def test_reader_accepts_only_whole_engine_frames_and_emits_preview(self):
        pixels = self.view.frames[0][1].tobytes()
        row = dict(state=dict(engine="mujoco"), ack=0, n=1, ts=9.5, pos=[0, 0, 0], focus=True)

        def packet(data, image):
            return json.dumps(data).encode() + b"\n" + image

        next_row = dict(row, n=2, ts=9.75)
        for invalid in (
            packet(next_row, pixels[:100]),
            packet(dict(next_row, state=dict(engine="gazebo")), pixels),
            packet(dict(next_row, n=3), pixels),
            packet(dict(next_row, ack=1), pixels),
            packet(dict(next_row, ts=9.4), pixels),
            packet(dict(next_row, ts=11), pixels),
            packet(dict(next_row, pos=[0, 0, float("nan")]), pixels),
            b"bad-json\n",
        ):
            preview = Mock()
            view = physics.PhysicsWindow("mujoco", "tester", preview)
            view._read(Mock(stdout=BytesIO(packet(row, pixels) + invalid)))
            self.assertTrue(view.closed)
            self.assertEqual(len(view.frames), 1)
            self.assertEqual(view.reply, row)
            self.assertEqual(view.frames[0][1].tobytes(), pixels)
            preview.assert_called_once()
            width, height, data = preview.call_args.args[0]
            self.assertEqual((width, height, len(data)), (256, 160, 256 * 160 * 3))

    def test_consecutive_rgb_and_bgra_transport(self):
        rgb, meta = self.view.video(self.stop, since=9)
        self.assertEqual(rgb[:, 0, 0, 0].tolist(), [10, 11, 12])
        self.assertEqual((meta["first_frame"], meta["last_frame"], meta["frames"]), (10, 12, 3))
        self.assertTrue(meta["realtime"] and meta["moving"])
        last, pixels = self.view.frames[-1]
        self.view.frames.append((dict(last, n=13, ts=9.95), pixels))
        with patch("skydive.direct.encode", return_value=b"encoded") as encode:
            data, meta = self.view.video(self.stop, sequence=False)
            self.assertEqual((data, meta["mime"]), (b"encoded", "video/mp4"))
            self.assertEqual(encode.call_args.args[0][:4], bytes([30, 20, 11, 255]))
            self.assertEqual(encode.call_args.kwargs["frames"], 3)

    def test_second_look_preserves_all_frames_and_reports_both_rates(self):
        with patch("skydive.direct.encode", return_value=b"video") as encode:
            _, meta = self.view.video(self.stop, sequence=False, slow_motion=True)
        self.assertEqual(meta["fps"], 6)
        self.assertEqual(meta["playback_fps"], 2)
        self.assertEqual(encode.call_args.args[3], 2)
        self.assertEqual(encode.call_args.kwargs["frames"], 3)

    def test_repeat_observation_must_wait_for_a_new_frame(self):
        self.view.video(self.stop)
        with patch.object(self.view.changed, "wait", side_effect=lambda _: self.stop.set()) as wait:
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.view.video(self.stop)
        wait.assert_called_once()

    def test_all_samples_must_follow_the_current_command(self):
        self.view.serial = 1
        self.view.frames[-1][0]["ack"] = 1
        with patch.object(self.view.changed, "wait", side_effect=lambda _: self.stop.set()):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.view.video(self.stop)

    def test_rejects_malformed_or_future_headers(self):
        row = self.view.frames[-1][0]
        for change in (
            dict(n=True),
            dict(ack=False),
            dict(ts=10.01),
            dict(ts=float("inf")),
            dict(ts=float("nan")),
            dict(pos=[1, 2]),
            dict(pos=[1, float("inf"), 2]),
            dict(focus="yes"),
            dict(state=None),
        ):
            with self.subTest(change=change):
                with patch.dict(row, change), self.assertRaisesRegex(ValueError, "invalid_frame_header"):
                    self.view.video(self.stop)

    def test_command_or_close_during_encode_invalidates_video(self):
        for field, value, code in (("serial", 1, "stale_video"), ("closed", True, "simulator_closed")):
            self.view._delivered = self.view.serial = 0
            with patch(
                "skydive.direct.encode", side_effect=lambda *_a, **_k: setattr(self.view, field, value)
            ):
                with self.assertRaisesRegex(ValueError, code):
                    self.view.video(self.stop, sequence=False)

    def test_rejects_gaps_interruption_and_single_frame(self):
        for count in (1, 7):
            with self.assertRaisesRegex(ValueError, "invalid_frames"):
                self.view.video(self.stop, count=count)
        self.view.frames[1][0]["n"] = 16
        with self.assertRaisesRegex(ValueError, "incomplete_video"):
            self.view.video(self.stop)
        self.stop.set()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.view.video(self.stop)


@skipUnless(find_spec("mujoco"), "optional MuJoCo engine required")
class CpuPhysicsTests(TestCase):
    def test_native_mujoco_free_flight_pause_and_resets(self):
        sim = physics_view.Physics("mujoco")
        initial = sim.state()
        sim.step(0.2)
        self.assertAlmostEqual(sim.d.qpos[0], -2 + 3.4 * 0.2, delta=0.01)
        self.assertGreater(sim.d.qpos[2], 1.5)
        pos = sim.d.qpos.copy()
        sim.apply("pause")
        sim.step(0.2)
        samples = sim.telemetry()
        self.assertTrue((pos == sim.d.qpos).all())
        self.assertGreater(len(samples), 2)
        self.assertEqual(samples[0]["t"], 0)
        sim.apply("reset")
        self.assertGreater(sim.state()["run_id"], initial["run_id"])
        self.assertAlmostEqual(sim.d.qpos[2], 1.5)
        with self.assertRaisesRegex(ValueError, "unknown_sim_command"):
            sim.apply("arbitrary")

    def test_bounded_controls(self):
        sim = physics_view.Physics("mujoco")
        for op in (
            "pause",
            "play",
            "slower",
            "faster",
            "gravity_down",
            "gravity_up",
            "height_down",
            "height_up",
            "trail_green",
            "marker_box",
            "top",
            "side",
            "reset",
        ):
            before = sim.state()
            sim.apply(op)
            self.assertTrue(physics.changed(op, before, sim.state()), op)
        for _ in range(8):
            sim.apply("faster")
            sim.apply("gravity_up")
            sim.apply("height_down")
        self.assertEqual((sim.speed, sim.gravity, sim.height), (4, 18, 0.5))

    @skipUnless(gazebo_lab.available(), "optional Gazebo Physics helper required")
    def test_gazebo_poses_drive_renderer_without_mujoco_dynamics(self):
        sim = physics_view.Physics("gazebo")
        sample = sim.telemetry()[30]
        with patch("mujoco.mj_step", side_effect=AssertionError("unexpected fallback")):
            sim.step(0.5)
            self.assertEqual(sim.d.qpos[:3].tolist(), [sample[k] for k in "xyz"])
            sim.apply("gravity_up")
            self.assertLess(sim.telemetry()[30]["z"], sample["z"])
