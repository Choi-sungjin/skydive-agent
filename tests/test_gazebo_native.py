"""Gazebo process isolation, window identity, pose order and control receipts. No GUI."""

from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import gazebo_native as native
from skydive.live_scope import Window


def state(iterations, paused=True):
    return dict(iterations=iterations, paused=paused, time=iterations / 1000)


def child(pid):
    process = Mock(pid=pid)
    process.poll.return_value = None
    return process


class NativeTests(TestCase):
    def setUp(self):
        self.app = native.GazeboNative()
        self.original = Window(42, 100, "org.gazebosim.Sim", "Gazebo Sim")

    def running(self):
        app = self.app
        app._client, app._gui = child(41), child(42)
        app._procs = [child(40), app._client, app._gui]
        app._binding = self.original
        app._receive(["stats", monotonic(), False, 1010, 1.01])
        return app

    def test_no_ambient_credentials_or_shared_partition(self):
        with patch.dict(
            native.os.environ, {"GZ_PARTITION": "other", "TOKEN": "unused", "GZ_RELAY": "other"}
        ):
            cmd, env = native._isolated("/isolated")
            _, other = native._isolated("/second")
        self.assertEqual(cmd[:2], [native.SANDBOX, "-p"])
        self.assertIn("deny network-outbound", cmd[2])
        self.assertNotIn("TOKEN", env)
        self.assertNotIn("GZ_RELAY", env)
        self.assertEqual(env["GZ_IP"], "127.0.0.1")
        self.assertEqual(env["HOME"], env["CFFIXED_USER_HOME"])
        self.assertEqual(env["HOME"], "/isolated")
        self.assertRegex(env["GZ_PARTITION"], "^skydive-[0-9a-f]{32}$")
        self.assertNotEqual(env["GZ_PARTITION"], other["GZ_PARTITION"])
        self.assertNotEqual(env["GZ_DISCOVERY_MSG_PORT"], env["GZ_DISCOVERY_SRV_PORT"])
        for key in ("GZ_DISCOVERY_MSG_PORT", "GZ_DISCOVERY_SRV_PORT"):
            self.assertIn("*:" + env[key], cmd[2])

    def test_missing_runtime_and_unknown_commands_never_launch(self):
        with (
            patch.object(native, "installed", return_value=False),
            patch.object(native.subprocess, "Popen") as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "gazebo_unavailable"):
                self.app.start()
            for op in (None, True, 4, [], "load", "../x.sdf", "play\nreset", "status"):
                with self.assertRaisesRegex(ValueError, "invalid_gazebo_action"):
                    self.app.action(op)
            spawn.assert_not_called()

    def test_only_stock_server_and_metal_gui_launch_and_reap_after_timeout(self):
        processes = [child(pid) for pid in range(40, 43)]
        processes[-1].wait.side_effect = [subprocess.TimeoutExpired("sim", 2), 0]
        with (
            TemporaryDirectory() as folder,
            patch.object(native, "BASE", Path(folder)),
            patch.object(native, "installed", return_value=True),
            patch.object(native, "Thread"),
            patch.object(native.subprocess, "Popen", side_effect=processes) as spawn,
        ):
            with self.assertRaisesRegex(ValueError, "gazebo_start_timeout"):
                self.app.start(timeout=0)
            self.assertEqual(list(Path(folder).iterdir()), [])
        server, transport, gui = spawn.call_args_list
        self.assertEqual(server.args[0][3:], [native.RUBY, native.GZ, "sim", "-s", "-r", native.WORLD])
        self.assertEqual(
            gui.args[0][3:],
            [
                native.RUBY,
                native.GZ,
                "sim",
                "-g",
                "--render-engine-gui-api-backend",
                "metal",
                "--gui-config",
                native.CONFIG,
            ],
        )
        self.assertEqual(transport.args[0][3:7], [native.PYTHON, "-I", "-B", "-u"])
        self.assertEqual(transport.args[0][-1], "--transport")
        self.assertEqual(transport.kwargs["stdin"], subprocess.PIPE)
        for call in spawn.call_args_list:
            self.assertEqual(call.kwargs["env"], gui.kwargs["env"])
            self.assertEqual(call.kwargs["cwd"], gui.kwargs["env"]["HOME"])
            self.assertTrue(call.kwargs["start_new_session"])
        self.assertIsNone(self.app.root_pid)
        self.assertTrue(self.app.close()["closed"])
        for proc in processes:
            proc.terminate.assert_called_once()
        processes[-1].kill.assert_called_once()

    def test_window_pins_process_title_and_id_excluding_ogre(self):
        def row(pid, number, title):
            return dict(
                kCGWindowOwnerPID=pid,
                kCGWindowNumber=number,
                kCGWindowName=title,
                kCGWindowLayer=0,
                kCGWindowBounds=dict(Width=1000, Height=803),
            )

        app = self.running()
        rows = [row(42, 100, "Gazebo Sim"), row(42, 101, "OgreWindow(0)_0"), row(43, 102, "Gazebo Sim")]
        cg = SimpleNamespace(CGWindowListCopyWindowInfo=lambda *_: rows, kCGWindowListOptionOnScreenOnly=1)
        with (
            patch.dict(native.sys.modules, {"Quartz": cg}),
            patch.object(native.os, "getpgid", return_value=42),
            patch.object(native, "_raise_window") as focus,
        ):
            self.assertEqual(app.window(), self.original)
            rows.append(row(42, 104, "Gazebo Sim"))
            with self.assertRaisesRegex(ValueError, "gazebo_window_unavailable"):
                app.focus()
            rows.pop(0)
            with self.assertRaisesRegex(ValueError, "gazebo_owner_changed"):
                app.action("play")
            app._procs.clear()
            focus.assert_not_called()

    def test_closed_process_or_stale_stats_prevent_command_and_capture(self):
        app = self.running()
        client = app._client
        with patch.object(native, "_window", return_value=self.original):
            app._stamp -= 2
            with self.assertRaisesRegex(ValueError, "gazebo_stale_stats"):
                app.action("play")
            client.stdin.write.assert_not_called()
            with self.assertRaisesRegex(ValueError, "gazebo_closed"):
                app.window()
            app = self.running()
            app._gui.poll.return_value = 0
            with self.assertRaisesRegex(ValueError, "gazebo_closed"):
                app.focus()

    def test_trace_order_reset_and_finite_values(self):
        app = self.running()
        with patch.object(native, "_window", return_value=self.original):
            for t in (0.0, 0.01, 0.01, 1.01):
                app._receive(["pose", t, 0.25, 0.5, 2.0])
            self.assertEqual([p["t"] for p in app.samples], [0.0, 0.01, 1.01])
            app.samples[0]["t"] = 99
            self.assertEqual(app.samples[0]["t"], 0.0)
            app._receive(["stats", monotonic(), True, 0, 0.0])
            self.assertFalse(app.samples)
            for t in (0.1, 0.2, 0.0):
                app._receive(["pose", t, 0.25, 0.0, 0.0])
            self.assertEqual([p["t"] for p in app.samples], [0.0])
            with self.assertRaisesRegex(ValueError, "gazebo_invalid_pose"):
                app._receive(["pose", 0.02, 0.25, float("nan"), 0.0])
            with self.assertRaisesRegex(ValueError, "gazebo_invalid_stats"):
                app._receive(["stats", monotonic() - 1, False, 2, 0.002])

    def test_late_or_negative_ack_and_broken_transport_are_terminal(self):
        app = self.running()
        app._sequence = 3
        for data in (["ack", 2, True], ["ack", 3, False], ["ack", 3, 1]):
            with self.assertRaisesRegex(ValueError, "gazebo_unconfirmed"):
                app._receive(data)
        app._receive(["ack", 3, True])
        self.assertEqual(app._ack, (3, app._serial))
        with self.assertRaisesRegex(ValueError, "gazebo_unconfirmed"):
            app._receive(["ack", 3, True])
        app._read(BytesIO(b"malformed\n"))
        with self.assertRaisesRegex(ValueError, "gazebo_closed"):
            app.window()

    def test_confirmations_need_two_matching_fresh_statistics(self):
        check = native._confirmed
        self.assertTrue(check("play", state(10), state(11, False), state(111, False)))
        self.assertFalse(check("play", state(10), state(11, False), state(11, False)))
        self.assertTrue(check("pause", state(10, False), state(15), state(15)))
        self.assertFalse(check("pause", state(10, False), state(15), state(16)))
        self.assertTrue(check("step", state(15), state(115), state(115)))
        self.assertFalse(check("step", state(15), state(116), state(116)))
        self.assertFalse(check("step", state(15), state(115, False), state(115)))
        self.assertTrue(check("reset", state(115), state(0), state(0)))
        self.assertFalse(check("reset", state(115), state(1), state(1)))

    def test_running_step_pauses_then_checks_ack_and_actual_iterations(self):
        app = self.running()
        wire = app._client.stdin
        pending = iter((None, 1012, 1012, None, 1112, 1112))

        def update(_):
            value = next(pending)
            if value is None:
                app._receive(["ack", app._sequence, True])
            else:
                app._receive(["stats", monotonic(), True, value, value / 1000])

        with (
            patch.object(native, "_window", return_value=self.original),
            patch.object(app._updates, "wait", side_effect=update),
        ):
            reply = app.action("step")
        self.assertEqual([call.args[0] for call in wire.write.call_args_list], [b"pause\n", b"step\n"])
        self.assertTrue(reply["ok"] and reply["verified"] and reply["paused"])
        self.assertEqual(reply["iterations"], 1112)
        self.assertEqual(reply["action"], "step")
