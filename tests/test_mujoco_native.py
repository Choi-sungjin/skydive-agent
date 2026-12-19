"""No GUI. Exercise fixed model identity, receipts and CPU-only MuJoCo state."""

from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import mujoco_native as native
from skydive.live_scope import Window


class NativeTests(TestCase):
    def test_prepare_is_explicit_and_never_overwrites(self):
        data = b'<mujoco model="demo"/>'
        with (
            TemporaryDirectory() as root,
            patch.object(native, "MODEL", Path(root).resolve() / "local" / "humanoid.xml"),
            patch.object(native, "MODEL_SHA256", sha256(data).hexdigest()),
            patch("urllib.request.urlopen", return_value=BytesIO(data)) as fetch,
        ):
            with self.assertRaisesRegex(ValueError, "model_unavailable"):
                native._xml()
            fetch.assert_not_called()
            self.assertTrue(native.prepare()["ok"])
            self.assertTrue(native.prepare()["ok"])
            native.MODEL.write_bytes(b"unrelated")
            with self.assertRaisesRegex(ValueError, "model_unavailable"):
                native.prepare()
            self.assertEqual(native.MODEL.read_bytes(), b"unrelated")
            fetch.assert_called_once_with(native.MODEL_URL, timeout=20)

    def test_wrong_digest_never_launches_or_installs(self):
        with (
            TemporaryDirectory() as folder,
            patch.object(native, "MODEL", Path(folder).resolve() / "missing.xml"),
            patch("urllib.request.urlopen", return_value=BytesIO(b"unexpected")),
            patch.object(native, "_binary"),
            patch.object(native.subprocess, "Popen") as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "model_unavailable"):
                native.prepare()
            self.assertFalse(native.MODEL.exists())
            with self.assertRaisesRegex(ValueError, "model_unavailable"):
                native.MuJoCoNative().start()
            spawn.assert_not_called()

    def test_no_custom_paths_commands_or_initial_poses(self):
        lab = native.MuJoCoNative()
        with (
            patch.object(native.subprocess, "Popen") as spawn,
            patch.object(lab, "_request") as send,
        ):
            for value in ("load", "../custom.xml", "pause\nplay", "other", True, []):
                with self.assertRaisesRegex(ValueError, "invalid_mujoco_action"):
                    lab.action(value)
                with self.assertRaisesRegex(ValueError, "invalid_mujoco_pose"):
                    lab.start(value)
            spawn.assert_not_called()
            send.assert_not_called()

    def test_launch_checks_ownership_and_reaps_failure(self):
        lab = native.MuJoCoNative()
        with (
            patch.object(native, "_binary"),
            patch.object(native, "_xml"),
            patch.object(native.subprocess, "Popen") as spawn,
            patch.object(lab, "_response", side_effect=ValueError("mujoco_timeout")),
        ):
            with self.assertRaisesRegex(ValueError, "mujoco_timeout"):
                lab.start(pose="one_leg")
            args, opts = spawn.call_args
            self.assertEqual(args[0][0], native.LAUNCHER)
            self.assertEqual(args[0][-2:], ["--worker", "one_leg"])
            self.assertIn("-I", args[0])
            self.assertTrue(opts["start_new_session"])
            self.assertEqual(set(opts["env"]), {"HOME", "CFFIXED_USER_HOME", "TMPDIR", "PATH"})
            spawn.return_value.stdin.close.assert_called_once()
            spawn.return_value.wait.assert_called_once()
            self.assertIsNone(lab.root_pid)
            self.assertTrue(lab.close()["closed"])

    def test_foreign_or_replaced_window_rejected(self):
        lab = native.MuJoCoNative()
        original = Window(pid=123, window=45, bundle=native.BUNDLE, name="MuJoCo")
        other = Window(pid=123, window=46, bundle=native.BUNDLE, name="MuJoCo")
        with patch.object(native, "_window", side_effect=[(original, {}), (other, {})]):
            self.assertEqual(lab.window(), original)
            with self.assertRaisesRegex(ValueError, "owner_changed"):
                lab.window()

    def test_occlusion_queries_only_the_original_id_and_keeps_process_checks(self):
        proc = Mock(pid=123)
        proc.poll.return_value = None
        row = dict(
            kCGWindowOwnerPID=123,
            kCGWindowNumber=47,
            kCGWindowLayer=0,
            kCGWindowBounds=dict(Width=1180, Height=717),
            kCGWindowIsOnscreen=False,
        )
        quartz = SimpleNamespace(
            kCGWindowListOptionIncludingWindow=8,
            CGWindowListCopyWindowInfo=Mock(return_value=[row]),
        )
        key = Window(pid=123, window=47, bundle=native.BUNDLE, name="MuJoCo")
        with (
            patch.dict("sys.modules", {"Quartz": quartz}),
            patch.object(native, "_process_path", return_value=Path("/mock/viewer")) as path,
            patch.object(native.os, "getpgid", return_value=123),
        ):
            self.assertEqual(native._window(proc, Path("/mock/viewer"), key)[0], key)
            quartz.CGWindowListCopyWindowInfo.assert_called_once_with(8, 47)
            quartz.CGWindowListCopyWindowInfo.return_value = [dict(row, kCGWindowNumber=48)]
            with self.assertRaisesRegex(ValueError, "window_unavailable"):
                native._window(proc, Path("/mock/viewer"), key)
            path.return_value = Path("/another/viewer")
            with self.assertRaisesRegex(ValueError, "owner_changed"):
                native._window(proc, Path("/mock/viewer"), key)

    def test_play_requires_clock_progress_and_pause_requires_stability(self):
        lab = native.MuJoCoNative()
        with patch.object(native, "sleep"), patch.object(lab, "_request") as send:
            for op, paused, end in (("play", False, 1.0), ("pause", True, 1.1)):
                send.side_effect = [dict(time=0.9), dict(time=1.0), dict(time=end, paused=paused)]
                with self.assertRaisesRegex(ValueError, "action_unconfirmed"):
                    lab.action(op)

    def test_does_not_raise_the_auxiliary_capture_badge_or_another_dialog(self):
        rect = dict(X=50, Y=46, Width=1180, Height=717)
        main = dict(
            AXSubrole="AXStandardWindow",
            AXPosition=SimpleNamespace(x=50, y=46),
            AXSize=SimpleNamespace(width=1180, height=717),
        )
        badge = dict(
            AXSubrole="AXDialog",
            AXPosition=SimpleNamespace(x=56, y=52),
            AXSize=SimpleNamespace(width=66, height=20),
        )
        root = dict(AXWindows=[badge, main])
        ax = SimpleNamespace(
            AXUIElementCopyAttributeValue=lambda node, key, _: (0, node.get(key)),
            AXValueGetValue=lambda value, kind, _: (True, value),
            kAXValueCGPointType=1,
            kAXValueCGSizeType=2,
        )
        self.assertIs(native._standard_window(root, rect, ax), main)
        for windows in ([badge], [dict(main, AXModal=True)], [main, main.copy()]):
            with self.assertRaisesRegex(ValueError, "mujoco_ax_window_unmatched"):
                native._standard_window(dict(AXWindows=windows), rect, ax)

    def test_viewer_handle_can_precede_window_registration(self):
        lab = native.MuJoCoNative()
        with (
            patch.object(native, "_binary"),
            patch.object(native, "_xml"),
            patch.object(native.subprocess, "Popen"),
            patch.object(native, "sleep"),
            patch.object(lab, "_response", return_value=dict(ok=True)),
            patch.object(lab, "_dimensions", return_value=dict(width=1180, height=717)),
            patch.object(
                lab,
                "_focus",
                side_effect=[
                    ValueError("mujoco_cg_window_unavailable"),
                    ValueError("mujoco_ax_windows_unavailable"),
                    None,
                ],
            ) as focus,
        ):
            try:
                self.assertTrue(lab.start()["ok"])
                self.assertEqual(focus.call_count, 3)
            finally:
                lab.close()

    def test_time_series_must_be_ordered_finite_and_match_latest_position(self):
        lab = native.MuJoCoNative()
        row = dict(t=1.0, x=1.0, y=2.0, z=3.0)
        with patch.object(lab, "_request") as send:
            for samples in (
                [],
                [row, row],
                [dict(row, t=-1)],
                [dict(row, x=0.0)],
                [dict(row, x=float("nan"))],
            ):
                send.return_value = dict(samples=samples, time=1.0, position=[1.0, 2.0, 3.0])
                with self.assertRaisesRegex(ValueError, "invalid_telemetry"):
                    lab.telemetry()


@skipUnless(find_spec("mujoco") and native.MODEL.is_file(), "prepare the optional official MuJoCo model")
class OfficialDynamicsTests(TestCase):
    def test_official_keyframes_real_torso_motion_and_reset(self):
        sim = native._Humanoid("squat")
        self.assertEqual((sim.model.nq, sim.model.nv, sim.model.nu, sim.model.nkey), (28, 27, 21, 4))
        for name, key in native.POSES.items():
            sim.reset(name)
            expected = sim.model.key(key).qpos if key else sim.model.qpos0
            self.assertEqual(sim.data.qpos.tolist(), expected.tolist())
            sim.step(0.05)
            self.assertEqual(sim.data.time, 0)
        sim.reset("one_leg")
        start = sim.sample()
        sim.apply(None, "play")
        for _ in range(50):
            sim.step(0.04)
        sim.apply(None, "pause")
        self.assertAlmostEqual(sim.data.time, 2.0, delta=0.006)
        self.assertLess(sim.data.qpos[2], start["z"] - 0.5)
        self.assertGreater(len(sim.trace), 30)
        self.assertEqual(sim.trace[0], start)
        sim.apply(None, "reset")
        self.assertEqual(list(sim.trace), [start])
        self.assertTrue(sim.paused)

    def test_camera_and_visualization_use_mujoco_public_structs(self):
        sim = native._Humanoid("stand")
        handle = SimpleNamespace(cam=sim.mj.MjvCamera(), opt=sim.mj.MjvOption())
        for camera in native.CAMERAS:
            sim.apply(handle, camera)
            self.assertEqual(sim.state(handle)["camera"], camera)
        for flag in ("joints", "contacts"):
            for state in ("on", "off"):
                sim.apply(handle, flag + "_" + state)
                self.assertEqual(sim.state(handle)[flag], state == "on")
        sim.apply(handle, "slower")
        self.assertEqual(sim.speed, 0.5)
        sim.apply(handle, "faster")
        self.assertEqual(sim.speed, 1.0)
