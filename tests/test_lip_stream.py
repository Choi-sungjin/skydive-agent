"""Synthetic timelines and in-memory worker pipes. No device or model access."""
import json
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import lip_model
from skydive.lip_capture import Segments
from skydive.lip_stream import LiveTake
from skydive.lipreading import DIMS, Frame, MAX_SECONDS


def frames(start, count=16, *, still=False):
    return [Frame(start + i / 20, (.14 if i % 2 and not still else .01,) * DIMS,
                  rgb=bytes([i % 256])) for i in range(count)]


class SegmentTests(TestCase):
    def setUp(self):
        self.jobs = []
        self.events = []
        self.segments = Segments(lambda rows, final: self.jobs.append((rows, final)),
                                 lambda kind, data: self.events.append((kind, data)))

    def feed(self, *groups):
        for rows in groups:
            for frame in rows:
                self.segments.add(frame)

    def finals(self):
        return [rows for rows, final in self.jobs if final]

    def test_brief_motion_before_and_after_speech_does_not_abort_reading(self):
        # First burst fails minimum frame count. Last is valid for landmarks
        # but too brief for the video model. Neither may reach its pipe.
        speech = frames(1)
        self.feed(frames(0, 4), speech, frames(3, 6))
        self.segments.finish()
        self.assertEqual(self.finals(), [speech])
        self.assertEqual(self.events, [("hint", "waiting")] * 2)
        self.assertTrue(all(rows[0].t == 1 for rows, _ in self.jobs))

    def test_only_brief_motion_reports_too_short_at_finish(self):
        self.feed(frames(0, 6))
        self.segments.tick(1.)
        self.assertEqual(self.jobs, [])
        with self.assertRaisesRegex(ValueError, "too_short"):
            self.segments.finish()

    def test_tracking_gap_flushes_without_bridging_missing_frames(self):
        first, second = frames(0), frames(1.5)
        self.feed(first)
        self.segments.tick(.89)
        self.segments.current.gap(.89, "face_changed")
        self.assertFalse(self.finals())
        self.segments.tick(1.2)
        self.segments.current.gap(1.2, "no_face")
        self.assertEqual(self.finals(), [first])
        self.feed(second)
        self.segments.finish()
        self.assertEqual(self.finals(), [first, second])

    def test_pause_commits_once_and_previews_are_snapshots(self):
        speech = frames(0, 27)
        self.feed(speech)
        previews = [rows for rows, final in self.jobs if not final]
        self.assertGreaterEqual(len(previews), 2)
        self.assertLess(len(previews[0]), len(previews[-1]))
        self.assertTrue(all(rows == speech[:len(rows)] for rows in previews))
        self.feed(frames(1.35, 32, still=True))
        self.assertEqual(len(self.finals()), 1)
        self.assertEqual(self.finals()[0][:len(speech)], speech)
        self.feed(frames(3))
        self.segments.finish()
        self.assertEqual(len(self.finals()), 2)
        self.assertLess(self.finals()[0][-1].t, self.finals()[1][0].t)

    def test_long_speech_splits_in_order_without_lost_frames(self):
        speech = frames(0, (MAX_SECONDS + 2) * 20)
        self.feed(speech)
        self.segments.finish()
        self.assertEqual(len(self.finals()), 2)
        self.assertEqual([point for rows in self.finals() for point in rows], speech)


def reply(*items):
    return json.dumps({"items": items}).encode() + b"\n"


class LiveTakeTests(TestCase):
    def setUp(self):
        self.events = []
        self.preview = Event()
        self.killed = Event()
        self.take = LiveTake(self.receive)
        self.decoder = Mock()
        self.decoder.poll.side_effect = lambda: 0 if self.killed.is_set() else None
        self.decoder.kill.side_effect = self.killed.set
        self.take.camera.collect = Mock()
        # Exercise actual framing and resampling with a one-byte substitute crop.
        for guard in (patch.object(lip_model, "PATCH_BYTES", 1),
                      patch("skydive.lip_capture.subprocess.Popen", return_value=self.decoder),
                      patch("skydive.lip_capture._environment", return_value={})):
            guard.start()
            self.addCleanup(guard.stop)

    def receive(self, kind, value):
        self.events.append((kind, value))
        if kind == "partial":
            self.preview.set()

    def assert_released(self):
        self.assertTrue(self.take.closed.is_set())
        self.assertTrue(self.take.camera.cancelled.is_set())
        self.assertTrue(self.killed.is_set())
        self.decoder.wait.assert_called_once()
        self.decoder.stdin.close.assert_called_once()
        self.decoder.stdout.close.assert_called_once()
        self.assertIsNone(self.take.process)
        self.assertFalse(self.take.pending)
        self.assertIsNone(self.take.sample)
        self.assertEqual(self.take.words, [])

    def test_latest_preview_replaces_only_unfinished_work(self):
        first, second, third = frames(0), frames(1), frames(2)
        self.take.push(first, final=True)
        self.take.push(second[:10], final=False)
        self.take.push(second[:12], final=False)
        self.assertEqual(list(self.take.pending), [(first, True), (second[:12], False)])
        self.take.push(second, final=True)
        self.take.push(third, final=True)
        self.take.push(frames(3), final=False)
        with self.assertRaisesRegex(ValueError, "model_timeout"):
            self.take.push(frames(3), final=True)
        self.assertEqual(list(self.take.pending), [(first, True), (second, True), (third, True)])

    def test_preview_is_revised_and_finals_are_joined_in_order(self):
        def collect(rgb, *, test_video, stream):
            self.assertTrue(rgb)
            stream(frames(0, 11), final=False)
            self.assertTrue(self.preview.wait(2))
            stream(frames(0), final=True)
            stream(frames(1), final=True)

        self.take.camera.collect.side_effect = collect
        self.decoder.stdout.readline.side_effect = [
            b'{"ready":true}\n', reply("오늘"), reply("내일"), reply("맑음", "흐림", "흐림")]
        self.take._run()
        self.assert_released()
        self.assertEqual([v for k, v in self.events if k == "partial"], ["오늘", "내일", "내일 맑음"])
        self.assertIn(("stream_end", None), self.events)
        self.assertEqual(self.events[-1], ("result", ["내일 맑음", "내일 흐림"]))
        self.assertNotIn("motion_sample", [k for k, _ in self.events])
        packets = [call.args[0] for call in self.decoder.stdin.write.call_args_list]
        self.assertEqual(packets[::2], [b"P 16\n", b"F 23\n", b"F 23\n"])
        self.assertEqual([len(p) for p in packets[1::2]], [16, 23, 23])

    def test_cancel_during_inference_drops_late_output_and_releases_pipes(self):
        decoding = Event()

        def read_reply(_):
            if not self.take.camera.collect.called:
                return b'{"ready":true}\n'
            decoding.set()
            self.killed.wait(2)
            return reply("늦은 결과")

        def collect(rgb, *, test_video, stream):
            stream(frames(0), final=True)
            self.assertTrue(decoding.wait(2))
            self.take.stop()

        self.take.camera.collect.side_effect = collect
        self.decoder.stdout.readline.side_effect = read_reply
        self.take._run()
        self.assert_released()
        self.assertFalse(any(k in ("partial", "motion_sample", "result", "error") for k, _ in self.events))

    def test_decoder_must_be_ready_before_camera_starts(self):
        self.decoder.stdout.readline.return_value = b'{"ready":false}\n'
        self.take._run()
        self.take.camera.collect.assert_not_called()
        self.assertEqual(self.events, [("error", "model_unavailable")])
        self.assert_released()

    def test_invalid_reply_aborts_active_capture_with_decoder_error(self):
        def collect(rgb, *, test_video, stream):
            stream(frames(0), final=True)
            self.assertTrue(self.take.camera.cancelled.wait(2))
            raise ValueError("cancelled")

        self.take.camera.collect.side_effect = collect
        self.decoder.stdout.readline.side_effect = [b'{"ready":true}\n', reply("첫줄\n다음줄")]
        self.take._run()
        self.assertEqual(self.events, [("error", "model_unavailable")])
        self.assert_released()
