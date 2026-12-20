"""Deterministic in-memory streams. No native capture, app, model or network."""
from io import BytesIO
import os
from pathlib import Path
import subprocess
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import direct, video

try:
    import numpy as np
except ImportError:
    np = None


def source(*, sequence=False, preview=None):
    stream = video.WindowVideo("browser", browser_pid=42, hd=not sequence, sequence=sequence,
                               realtime=True, preview=preview)
    # Tiny synthetic packets exercise parsing without consuming live video memory.
    stream.width = stream.height = 4
    stream.size = 64
    return stream


def sample(index, time, level, observed=None):
    pixels = bytes([1, 2, level, 255]) * 16
    return video.Sample(index, time, time if observed is None else observed, pixels)


def packet(value):
    header = video.LIVE_HEADER.pack(b"SDV1", value.number, round(value.sampled * 1e9),
                                    round(value.observed * 1e9))
    return header + value.pixels


def append(stream, *values):
    with stream.changed:
        stream.samples.extend(values)
        stream.count = values[-1].number
        stream.changed.notify_all()


class RealtimeSegments(TestCase):
    def setUp(self):
        self.stop = Event()
        self.clock = Mock(return_value=100.0)
        for module in ["video", "direct"]:
            obj = patch(f"skydive.{module}.monotonic", self.clock)
            obj.start()
            self.addCleanup(obj.stop)

    def subscription(self, *streams, preview=None):
        for item in streams:
            item.start = Mock()
        stub = patch("skydive.direct.WindowVideo", side_effect=streams)
        self.open = stub.start()
        self.addCleanup(stub.stop)
        owner = direct.DirectVideo(self.stop, sequence=streams[0].sequence, realtime=True, preview=preview)
        self.addCleanup(owner.close)
        return owner

    @skipUnless(np is not None, "RGB output requires NumPy")
    def test_first_pair_is_immediate_and_same_subscription_tracks_slow_consumer(self):
        stream = source(sequence=True)
        first = [sample(1, 99.83, 5), sample(2, 100., 6)]
        append(stream, *first)
        preview = Mock()
        owner = self.subscription(stream, preview=preview)
        with patch.object(stream.changed, "wait", side_effect=AssertionError("waited for three seconds")):
            result = owner.read("browser", pid=42)
        self.assertEqual(result[:, 0, 0].tolist(), [[5, 2, 1], [6, 2, 1]])
        self.assertEqual(owner.metadata["frames"], 2)
        self.assertEqual(owner.metadata["fps"], 6)
        self.assertEqual(owner.metadata["duration_ms"], 333)
        self.assertEqual(owner.metadata["measured_fps"], 5.88)
        self.assertEqual(owner.metadata["age_ms"], 0)
        self.assertEqual(owner.metadata["dropped_frames"], 0)
        # Simulate lengthy inference while the producer continues to replace old samples.
        self.clock.return_value = 120.
        append(stream, *(sample(i, 120 - (122-i) / 6, i) for i in range(3, 123)))
        self.assertEqual(len(stream.samples), 6)
        result = owner.read("browser", pid=42)
        self.assertEqual(result[:, 0, 0, 0].tolist(), [117, 118, 119, 120, 121, 122])
        self.assertEqual(owner.metadata["dropped_frames"], 114)
        self.assertEqual(owner.metadata["total_dropped_frames"], 114)
        self.assertEqual((owner.clips, owner.frames), (2, 8))
        self.open.assert_called_once_with("browser", browser_pid=42, window=None, document=None,
                                          sequence=True, realtime=True, preview=preview)

    @skipUnless(np is not None, "RGB output requires NumPy")
    def test_incremental_visual_poll_is_nonblocking_and_tracks_only_bound_target(self):
        stream = source(sequence=True)
        owner = self.subscription(stream)
        append(stream, sample(1, 99.83, 5), sample(2, 100., 6))
        owner.read("browser", pid=42)
        original = owner.metadata
        with patch.object(stream.changed, "wait", side_effect=AssertionError("blocked")):
            self.assertIsNone(owner.poll(self.stop))
            self.assertEqual(owner.motion(), 0.0)
            self.clock.return_value = 101.
            append(stream, sample(7, 100.83, 205), sample(8, 101., 206))
            self.assertGreater(owner.motion(), 0.1)
            pixels, updated = owner.poll(self.stop)
            self.assertEqual(pixels[:, 0, 0, 0].tolist(), [205, 206])
            self.assertEqual((updated["first_frame"], updated["last_frame"]), (7, 8))
            self.assertIs(owner.metadata, original)
            self.assertIsNone(owner.poll(self.stop))
            owner.mark_action()
            self.assertIsNone(owner._grid)
            stream.done.set()
            with self.assertRaisesRegex(RuntimeError, "stream_stopped"):
                owner.poll(self.stop)
        self.open.assert_called_once()

    def test_after_action_discards_dequeued_and_in_flight_pre_action_frames(self):
        stream = source()
        owner = self.subscription(stream)
        append(stream, sample(1, 99.83, 1), sample(2, 100, 2))
        with patch("skydive.direct.encode", return_value=b"mp4") as encode:
            owner.read("browser", pid=42)
            self.clock.return_value = 101
            owner.mark_action()
            append(stream, sample(3, 100.2, 3), sample(4, 100.8, 4),
                   sample(5, 101.02, 5, observed=100.99),
                   sample(6, 101.2, 6), sample(7, 101.36, 7))
            self.clock.return_value = 101.4
            owner.read("browser", pid=42)
            self.assertEqual(encode.call_args.args[0], stream.samples[-2].pixels + stream.samples[-1].pixels)
            self.assertEqual(encode.call_args.kwargs["frames"], 2)
        self.assertEqual(owner.metadata["first_frame"], 6)
        self.assertEqual(owner.metadata["last_frame"], 7)
        self.assertEqual(owner.metadata["age_ms"], 40)
        self.assertEqual(owner.metadata["dropped_frames"], 3)

    def test_short_static_tail_and_newest_contiguous_motion_burst(self):
        stream = source()
        append(stream, *(sample(i, 100 - (9-i) / 6, v)
                         for i, v in enumerate([1, 2, 2, 2, 2, 2, 3, 4, 4], 1)))
        clip = stream.latest(0, self.stop)
        self.assertEqual((clip.first, clip.last), (6, 9))
        self.assertEqual(list(clip.pixels[2::64]), [2, 3, 4, 4])
        self.clock.return_value = 102
        append(stream, *(sample(i, 102 - (21-i) / 6, 7) for i in range(10, 22)))
        clip = stream.latest(9, self.stop)
        self.assertEqual((clip.first, clip.last), (20, 21))

    def test_no_repeat_no_single_image_and_no_stale_packet(self):
        for entries, after in [
            ([sample(1, 100, 5)], 0),
            ([sample(1, 99.84, 5), sample(2, 100, 5, observed=99.84)], 0),
            ([sample(1, 99.84, 5), sample(2, 100, 6)], 1),
            ([sample(1, 99.84, 5), sample(3, 100, 6)], 0),
            ([sample(1, 90, 5), sample(2, 90.16, 6)], 0),
        ]:
            with self.subTest(after=after, count=len(entries)):
                stream = source()
                append(stream, *entries)
                stopped = Event()
                with patch.object(stream.changed, "wait", side_effect=lambda **kwargs: stopped.set()), \
                        self.assertRaisesRegex(RuntimeError, "cancelled"):
                    stream.latest(after, stopped)

    def test_realtime_bounds_and_fixed_mode_are_distinct(self):
        for sequence, expected, fixed in [(True, (6, 6), (2, 6)), (False, (6, 9), (6, 18))]:
            live = source(sequence=sequence)
            old = video.WindowVideo("calculator", hd=not sequence, sequence=sequence)
            self.assertEqual((live.fps, live.frames), expected)
            self.assertEqual((old.fps, old.frames), fixed)
            with self.assertRaisesRegex(RuntimeError, "stream_format_changed"):
                old.latest(0, self.stop)
            with self.assertRaisesRegex(RuntimeError, "stream_format_changed"):
                live.clip(0, self.stop)

    def test_switch_discards_previous_window_and_accumulates_unsent_frames(self):
        first, second = source(), source()
        append(first, sample(1, 99.8, 1), sample(2, 100, 2))
        append(second, sample(1, 99.8, 10), sample(2, 100, 11))
        owner = self.subscription(first, second)
        with patch("skydive.direct.encode", return_value=b"mp4") as encode:
            owner.read("browser", pid=42)
            append(first, sample(3, 100.1, 3), sample(4, 100.2, 4))
            owner.read("browser", pid=55)
        self.assertTrue(first.done.is_set())
        self.assertFalse(first.samples)
        self.assertEqual(owner.metadata["dropped_frames"], 2)
        self.assertEqual(owner.metadata["first_frame"], 1)
        self.assertEqual(list(encode.call_args.args[0][2::64]), [10, 11])

    def test_stale_during_encoding_is_discarded(self):
        stream = source()
        append(stream, sample(1, 99.8, 1), sample(2, 100, 2))
        owner = self.subscription(stream)

        def slow(*args, **kwargs):
            self.clock.return_value = 102
            return b"late"

        with patch("skydive.direct.encode", side_effect=slow), self.assertRaisesRegex(RuntimeError, "stale_video"):
            owner.read("browser", pid=42)
        self.assertIsNone(owner.metadata)
        self.assertEqual(owner.frames, 0)

    def test_timing_framing_rejects_wrong_magic_future_and_decreasing_clock(self):
        valid = packet(sample(1, 99.9, 6))
        for data in (b"short", b"OLD!" + valid[4:], valid * 2, packet(sample(1, 110, 1)),
                     packet(sample(1, 99, 1, observed=100))):
            stream = source()
            stream.proc = Mock(stdout=BytesIO(data), stderr=BytesIO())
            stream._read()
            self.assertEqual(stream.error, "invalid_stream_packet")
            self.assertTrue(stream.done.is_set())

    def test_old_binary_rejected_before_raw_frame_payload_is_read(self):
        info = dict(ok=True, permission=True, width=1024, height=640, fps=6, format="BGRA")
        with patch("skydive.video.availability", return_value=info), patch("subprocess.Popen") as spawn:
            with self.assertRaisesRegex(RuntimeError, "build_native_first"):
                source().start(self.stop)
            spawn.assert_not_called()


class LivePreviewTests(TestCase):
    @skipUnless(np is not None, "RGB preview requires NumPy")
    def test_preview_downsamples_both_native_stream_sizes_to_packed_rgb(self):
        for sequence in (False, True):
            seen = []

            def show(item):
                seen.append(item)
                stream.done.set()

            stream = video.WindowVideo("calculator", hd=not sequence, sequence=sequence,
                                       realtime=True, preview=show)
            pixels = bytes([3, 2, 1, 255]) * (stream.width * stream.height)
            append(stream, video.Sample(1, 1., 1., pixels))
            stream._preview(Event())
            self.assertEqual(seen, [(256, 160, bytes([1, 2, 3]) * (256 * 160)), None])
            stream.close()

    @skipUnless(np is not None, "RGB preview requires NumPy")
    def test_preview_is_immutable_latest_only_and_does_not_block_capture(self):
        seen, entered, resume, delivered = [], Event(), Event(), Event()

        def preview(value):
            seen.append(value)
            if len(seen) == 1:
                entered.set()
                resume.wait(3)
            elif value:
                delivered.set()

        stream = source(preview=preview)
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, "rb")
        writer = os.fdopen(write_fd, "wb", buffering=0)
        proc = Mock(stdout=reader, stderr=BytesIO())
        proc.poll.return_value = None
        proc.terminate.side_effect = writer.close
        info = dict(ok=True, permission=True, width=4, height=4, fps=6, format="BGRA",
                    realtime_protocol="SDV1", realtime_fps=6)
        with patch("skydive.video.availability", return_value=info), \
                patch("subprocess.Popen", return_value=proc) as spawn:
            stream.start(Event())
        try:
            self.assertEqual(spawn.call_args.kwargs["env"]["SKYDIVE_LIVE_REALTIME"], "1")
            writer.write(packet(sample(1, 10, 1)))
            self.assertTrue(entered.wait(2))
            for i in range(2, 9):
                writer.write(packet(sample(i, 10 + i / 6, i)))
            with stream.changed:
                self.assertTrue(stream.changed.wait_for(lambda: stream.count == 8, timeout=2))
            resume.set()
            self.assertTrue(delivered.wait(2))
        finally:
            resume.set()
            stream.close()
            writer.close()
        self.assertEqual(seen, [(4, 4, bytes([1, 2, 1]) * 16), (4, 4, bytes([8, 2, 1]) * 16), None])


class RealtimeCodecTests(TestCase):
    def test_unaligned_or_single_frame_refused_before_encoder(self):
        with patch("subprocess.run") as run:
            for body, count in [(bytes(64), 1), (bytes(127), 2), (bytes(128), 3)]:
                with self.assertRaisesRegex(RuntimeError, "incomplete_video"):
                    direct.encode(body, 4, 4, 6, frames=count)
            run.assert_not_called()

    def test_local_h264_round_trip_variable_duration(self):
        try:
            ffmpeg = direct.encoder()
        except RuntimeError:
            self.skipTest("local ffmpeg unavailable")
        if not Path(ffmpeg).is_file():
            self.skipTest("local ffmpeg unavailable")
        for count in (2, 5, 9):
            with self.subTest(frames=count):
                raw = b"".join(bytes([15 * i] * 3 + [255]) * (64 * 48) for i in range(count))
                data = direct.encode(raw, 64, 48, 6, frames=count)
                result = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", "pipe:0",
                                         "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                                        input=data, capture_output=True, check=True, timeout=8)
                self.assertEqual(len(result.stdout), 64 * 48 * count)
                for i, value in enumerate(result.stdout[::64 * 48]):
                    self.assertAlmostEqual(value, 15 * i, delta=3)
