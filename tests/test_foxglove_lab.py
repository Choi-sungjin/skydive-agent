"""Synthetic telemetry and isolated process checks only. Never launch a GUI."""

from importlib.util import find_spec
import json
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import foxglove_lab as lab


class RecordingTests(TestCase):
    def test_invalid_samples_are_rejected(self):
        first = dict(t=0, x=0, z=3)
        for bad in (
            [],
            [first],
            [first, first],
            [first, dict(first, t=-1)],
            [first, dict(first, t=1, z=float("nan"))],
            [first, "other"],
            [first, dict(first, t=1, x=True)],
        ):
            with self.subTest(sample=bad), self.assertRaisesRegex(ValueError, "invalid_telemetry"):
                lab._samples(bad)

    @skipUnless(
        all(find_spec(k) for k in ("mcap", "mcap_protobuf", "foxglove_schemas_protobuf", "PIL")),
        "optional Foxglove recording packages",
    )
    def test_real_mcap_numeric_camera_and_scene_agree(self):
        from mcap.reader import make_reader
        from foxglove_schemas_protobuf.SceneUpdate_pb2 import SceneUpdate
        from foxglove_schemas_protobuf.CompressedImage_pb2 import CompressedImage

        samples = [dict(t=n / 10, x=n, z=n * n) for n in range(5)]
        with TemporaryDirectory() as root:
            path = Path(root) / lab.FILENAME
            receipt = lab.write_mcap(path, samples)
            self.assertEqual(receipt["duration"], 0.4)
            with self.assertRaises(FileExistsError):
                lab.write_mcap(path, samples)
            rows = {topic: [] for topic in lab.TOPICS}
            with path.open("rb") as handle:
                for _, channel, message in make_reader(handle, validate_crcs=True).iter_messages():
                    rows[channel.topic].append(message)
        numeric, camera, scene = rows.values()
        self.assertEqual([json.loads(m.data) for m in numeric], samples)
        self.assertEqual([m.log_time for m in numeric], [m.log_time for m in camera])
        self.assertEqual([m.log_time for m in numeric], [m.log_time for m in scene])
        images = [CompressedImage.FromString(m.data) for m in camera]
        self.assertTrue(all(f.format == "jpeg" and f.data.startswith(b"\xff\xd8") for f in images))
        self.assertNotEqual(images[0].data, images[-1].data)
        obj = SceneUpdate.FromString(scene[-1].data).entities[0]
        self.assertEqual(obj.spheres[0].pose.position.z, samples[-1]["z"])


class IsolationTests(TestCase):
    def setUp(self):
        self.owner = lab.FoxgloveLab()
        self.owner.process = Mock(pid=11223)
        self.owner.process.poll.return_value = None

    def test_never_targets_a_personal_process_or_replacement_window(self):
        other = dict(pid=9876, bundle=lab.BUNDLE, window=12, name="Foxglove")
        ours = dict(other, pid=11223, window=25)
        with patch.object(
            lab, "local_windows", side_effect=[[other], [ours, other], [dict(ours, window=26)]]
        ):
            with self.assertRaises(RuntimeError):
                self.owner.window()
            self.assertEqual(self.owner.window().window, 25)
            with self.assertRaises(RuntimeError):
                self.owner.window()

    def test_only_exact_unique_playback_action_is_allowed(self):
        button = dict(index=1, actions=["click"], label="Play")
        with patch.object(lab, "native_action") as click:
            with self.assertRaises(ValueError):
                self.owner._press({}, "Sign in", agent="claude-team")
            with self.assertRaises(RuntimeError):
                self.owner._press({"elements": [button, button]}, "Play", agent="claude-team")
            with self.assertRaises(RuntimeError):
                self.owner._press({"elements": [dict(button, label="Play other")]}, "Play", agent="claude-team")
            click.assert_not_called()

    def test_agent_follows_startup_and_playback_buttons_without_reusing_an_old_profile(self):
        # No desktop or model calls. Keep the exact profile until the pointer renderer.
        views = iter([["Maybe later"], ["Topics", "Play"], ["Play"], ["Seek forward"], ["Play"]])

        def control(action, window, **params):
            if action == "inspect":
                buttons = [
                    dict(label=label, index=i, actions=["click"])
                    for i, label in enumerate(next(views), 1)
                ]
                return dict(ok=True, elements=buttons, snapshot="test")
            return dict(ok=True)

        player = lab.FoxgloveLab()
        with (
            patch.object(lab, "installed", return_value=True),
            patch.object(lab, "write_mcap", return_value={}),
            patch.object(lab.subprocess, "Popen", return_value=self.owner.process),
            patch.object(lab, "_trajectory_clock", return_value=1),
            patch.object(lab, "sleep"),
            patch.object(player, "window", return_value=Mock(pid=11223)),
            patch.object(lab, "native_action", side_effect=control) as invoke,
        ):
            try:
                player.start(agent="gemini-helium-xhigh-2")
                player.action("forward", agent="claude-team")
            finally:
                self.owner.process.poll.return_value = 0
                player.close()
        calls = [(item.args[0], item.kwargs["agent"]) for item in invoke.call_args_list]
        self.assertEqual(
            calls,
            [(op, "gemini-helium-xhigh-2") for op in ("inspect", "click", "inspect", "click", "inspect")]
            + [(op, "claude-team") for op in ("inspect", "click", "inspect")],
        )

    def test_play_requires_a_changing_clock_and_real_pause_button(self):
        view = {"elements": [dict(label="Pause")]}
        with (
            patch.object(self.owner, "_press"),
            patch.object(self.owner, "window", return_value=Mock(pid=11223)),
            patch.object(self.owner, "_view", return_value=view),
            patch.object(lab, "sleep"),
            patch.object(lab, "_trajectory_clock", side_effect=[1.0, 1.0, 1.0, 1.25]),
        ):
            with self.assertRaisesRegex(RuntimeError, "clock_stalled"):
                self.owner.action("play")
            reply = self.owner.action("play")
            self.assertTrue(reply["progress_verified"])
            self.assertTrue(reply["trajectory_visible"])
            self.assertEqual(reply["action"], "play")
            self.assertEqual(reply["position"], 0.25)
        self.assertAlmostEqual(lab._clock("2023-11-15 7:13:21.571 AM KST"), 26001.571)

    def test_close_checks_session_ownership_and_is_idempotent(self):
        with (
            patch.object(lab.os, "getpgid", side_effect=[9876, 11223]),
            patch.object(lab.os, "killpg") as stop,
        ):
            with self.assertRaises(RuntimeError):
                self.owner.close()
            stop.assert_not_called()
            self.owner.close()
            self.owner.close()
            stop.assert_called_once_with(11223, signal.SIGTERM)
