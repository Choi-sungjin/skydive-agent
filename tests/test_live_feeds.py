"""Deterministic in-memory window feeds. Never launch a helper, encoder or app."""

from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import live_feeds, video

try:
    import numpy as np
    import PIL.Image  # noqa: F401
except ImportError:
    np = None


def window(pid=82, number=301):
    return SimpleNamespace(pid=pid, window=number, bundle="test.viewer")


class ChildSelectors(TestCase):
    def test_simulator_root_and_descendant_share_only_numeric_selectors(self):
        for key, pid in (("mujoco", 81), ("gazebo", 82)):
            stream = video.WindowVideo(key, window=window(pid), child_root=81)
            self.assertEqual(stream.selector, ["--watch-child", "81", str(pid), "301"])
        high = video.WindowVideo("gazebo", window=window(2**31 - 1, 2**32 - 1), child_root=2)
        self.assertEqual(high.selector, ["--watch-child", "2", "2147483647", "4294967295"])

    def test_binding_is_exclusive_and_matches_native_integer_ranges(self):
        bad = [
            dict(app="browser"),
            dict(app="foxglove"),
            dict(window=None),
            dict(window=object()),
            dict(browser_pid=82),
            dict(document="notes"),
        ]
        for pid in (False, 0, 1, -2, "82", 82.0, 2**31):
            bad.extend((dict(child_root=pid), dict(window=window(pid))))
        for number in (True, 0, -1, "301", 301.0, 2**32):
            bad.append(dict(window=window(number=number)))
        for fields in bad:
            args = dict(app="gazebo", window=window(), child_root=81) | fields
            with (
                self.subTest(fields=fields),
                self.assertRaisesRegex(ValueError, "^invalid_simulator_binding$"),
            ):
                video.WindowVideo(**args)

    def test_existing_browser_and_window_bindings_remain_distinct(self):
        self.assertEqual(video.WindowVideo("browser", browser_pid=82).selector, ["--watch-browser", "82"])
        self.assertEqual(
            video.WindowVideo("foxglove", window=window()).selector,
            ["--watch-window", "82", "test.viewer", "301"],
        )
        with self.assertRaisesRegex(ValueError, "missing_owned_browser"):
            video.WindowVideo("browser")


def sample(number, timestamp, red, observed=None):
    # A tiny solid BGRX frame. Non-opaque X catches alpha leakage and channel swaps.
    return video.Sample(
        number, timestamp, timestamp if observed is None else observed, bytes((3, 17, red, 77)) * 4
    )


def push(stream, *items):
    with stream.changed:
        stream.samples.extend(items)
        stream.count = items[-1].number
        stream.changed.notify_all()


def burst(stream, first=1, red=10, end=100.0, count=3):
    push(stream, *(sample(first + i, end - (count - i - 1) / 6, red + i) for i in range(count)))


@skipUnless(np is not None, "Live RGB composition requires NumPy and Pillow")
class FeedTests(TestCase):
    def setUp(self):
        self.stop, self.turn = Event(), Event()
        self.preview = Mock()
        self.feeds = live_feeds.LiveFeeds(self.stop, self.preview)
        self.clock = self.enter_patch("skydive.live_feeds.monotonic", return_value=100.0)
        self.sleep = self.enter_patch(
            "skydive.live_feeds.sleep", side_effect=AssertionError("unexpected wait")
        )
        self.enter_patch("subprocess.Popen", side_effect=AssertionError("unexpected subprocess"))
        self.start = self.enter_patch("skydive.video.WindowVideo.start", autospec=True)
        self.encode = self.enter_patch("skydive.direct.encode", return_value=b"encoded")
        self.addCleanup(self.feeds.close)

    def enter_patch(self, target, **kwargs):
        item = patch(target, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def attach(self, key="mujoco"):
        if key == "browser":
            self.feeds.attach(key, browser_pid=77)
        elif key == "foxglove":
            self.feeds.attach(key, window=window(78))
        else:
            self.feeds.attach(key, window=window(), child_root=81)
        stream = self.feeds.sources[key]
        self.start.assert_called_with(stream, self.stop)
        self.assertTrue(stream.sequence and stream.realtime)
        self.assertEqual((stream.width, stream.height, stream.fps), (768, 480, 6))
        stream.width = stream.height = 2
        stream.size = 16
        return stream

    def test_motion_probe_does_not_consume_or_publish_pixels(self):
        left, right = self.attach(), self.attach("browser")
        for stream in (left, right):
            burst(stream)
        self.feeds.take(self.turn, sequence=True)
        self.clock.return_value = 101.0
        burst(left, first=7, end=101.0)
        self.assertEqual(self.feeds.motion(self.turn), 0)
        burst(right, first=7, end=101.0, red=120)
        self.assertGreater(self.feeds.motion(self.turn), 0.1)
        self.assertEqual(self.feeds.last, {"mujoco": 3, "browser": 3})
        self.assertEqual(self.feeds.delivered, 3)
        self.preview.assert_called_once()
        self.feeds.mark()
        self.assertFalse(self.feeds._grid)
        self.turn.set()
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            self.feeds.motion(self.turn)

    def test_registration_limits_release_all_samples_and_clear_preview(self):
        streams = [self.attach()]
        with self.assertRaisesRegex(ValueError, "invalid_feed"):
            self.attach()
        streams.extend(self.attach(key) for key in ("gazebo", "browser", "foxglove"))
        with self.assertRaisesRegex(ValueError, "invalid_feed"):
            self.feeds.attach("extra")
        self.assertEqual(self.start.call_count, 4)
        for stream in streams:
            burst(stream)
        self.feeds.close()
        self.feeds.close()
        self.assertTrue(all(s.done.is_set() and not s.samples for s in streams))
        self.preview.assert_called_once_with(None)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.feeds.attach("extra")
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.feeds.incremental(self.turn)

    def test_partial_start_is_not_published_and_is_cleaned_up(self):
        first = self.attach()
        self.start.side_effect = RuntimeError("screen_permission_required")
        with self.assertRaisesRegex(RuntimeError, "screen_permission_required"):
            self.attach("gazebo")
        failed = self.start.call_args.args[0]
        self.assertEqual(self.feeds.sources, {"mujoco": first})
        self.feeds.close()
        self.assertTrue(first.done.is_set() and failed.done.is_set())

    def test_four_aligned_views_follow_attachment_order_and_keep_independent_ranges(self):
        keys = ("browser", "mujoco", "foxglove", "gazebo")
        for i, key in enumerate(keys):
            burst(self.attach(key), first=100 * i + 1, red=40 * i + 10, end=100.0 - i * 0.02)
        clip, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual((clip.shape, clip.dtype), ((3, 720, 1152, 3), np.uint8))
        for i, key in enumerate(keys):
            x, y = (i % 2) * 576, (i // 2) * 360
            self.assertEqual(clip[:, y, x].tolist(), [[40 * i + 10 + t, 17, 3] for t in range(3)])
            self.assertEqual(meta["ranges"][key], [100 * i + 1, 100 * i + 3])
        self.assertEqual(meta["windows"], list(keys))
        self.assertEqual(
            (meta["frames"], meta["fps"], meta["age_ms"], meta["duration_ms"]), (3, 6, 60, 333)
        )
        self.assertEqual(self.feeds.delivered, 3)
        self.preview.assert_called_once_with((288, 180, clip[-1, ::4, ::4].tobytes()))
        self.encode.assert_not_called()

    def test_compact_streams_keep_six_hz_and_same_time_order(self):
        self.feeds.compact = True
        for key in ("gazebo", "mujoco", "foxglove", "browser"):
            self.feeds.attach(key, **({"browser_pid": 77} if key == "browser" else {"window": window()}))
            stream = self.feeds.sources[key]
            self.assertEqual(
                (stream.width, stream.height, stream.fps, stream.realtime), (384, 256, 6, True)
            )
            stream.width = stream.height = 2
            stream.size = 16
            burst(stream)
        clip, meta = self.feeds.take(self.turn, sequence=True, count=2)
        self.assertEqual(clip.shape, (2, 480, 768, 3))
        self.assertEqual(meta["fps"], 6)
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [11, 12])

    def test_reading_target_keeps_native_resolution_for_cloud_video(self):
        self.feeds.detail_key = "browser"
        for i, key in enumerate(("gazebo", "mujoco", "foxglove", "browser")):
            self.feeds.attach(key, **({"browser_pid": 77} if key == "browser" else {"window": window()}))
            stream = self.feeds.sources[key]
            self.assertEqual((stream.width,stream.height),(768,480))
            stream.width = stream.height = 2
            stream.size = 16
            burst(stream, red=10+i*30)
        clip, meta = self.feeds.take(self.turn, sequence=True, count=2)
        self.assertEqual(clip.shape, (2,480,1024,3))
        self.assertEqual(meta["detail_view"], "browser")
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [101, 102])
        self.assertEqual(clip[-1, ::160,-1,0].tolist(), [12,42,72])
        self.assertEqual(len(meta["ranges"]), 4)

    def test_readable_window_uses_large_left_area_without_losing_tracking(self):
        self.feeds.compact = True
        self.feeds.detail_key = "browser"
        for i, key in enumerate(("gazebo", "mujoco", "foxglove", "browser")):
            self.feeds.attach(key, **({"browser_pid": 77} if key == "browser" else {"window": window()}))
            stream = self.feeds.sources[key]
            self.assertEqual(stream.width, 768 if key == "browser" else 384)
            stream.width = stream.height = 2
            stream.size = 16
            burst(stream, red=10 + i * 30)
        clip, meta = self.feeds.take(self.turn, sequence=True, count=2)
        self.assertEqual(clip.shape, (2, 360, 768, 3))
        self.assertEqual(meta["detail_view"], "browser")
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [101, 102])
        self.assertEqual(clip[-1, ::120, -1, 0].tolist(), [12, 42, 72])
        self.assertEqual(len(meta["ranges"]), 4)

    def test_new_layout_keeps_all_sources_and_never_reuses_an_older_timeline(self):
        self.feeds.compact = True
        self.feeds.detail_key = "browser"
        for i, key in enumerate(("gazebo", "mujoco", "foxglove", "browser")):
            self.feeds.attach(key, **({"browser_pid": 77} if key == "browser" else {"window": window()}))
            stream = self.feeds.sources[key]
            stream.width = stream.height = 2
            stream.size = 16
            burst(stream, red=10 + i * 30)
        with self.assertRaisesRegex(ValueError, "invalid_feed"):
            self.feeds.take(self.turn, sequence=True, count=2, focus="another")
        clip, meta = self.feeds.take(self.turn, sequence=True, count=2, focus="foxglove")
        self.assertEqual(meta["detail_view"], "foxglove")
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [71, 72])
        self.assertEqual(clip[-1, ::120, -1, 0].tolist(), [12, 42, 102])
        self.assertEqual(len(meta["ranges"]), 4)
        self.feeds.enable_timeline(5)
        with self.assertRaisesRegex(ValueError, "invalid_feed"):
            self.feeds.take(self.turn, sequence=True, count=2, focus="gazebo")

    def test_three_views_leave_unused_tile_blank(self):
        for key in ("mujoco", "gazebo", "browser"):
            burst(self.attach(key), count=2)
        clip, fps = self.feeds.incremental(self.turn)
        self.assertEqual(fps, 6)
        self.assertTrue(np.all(clip[:, 360:, 576:] == (19, 24, 29)))
        self.assertEqual(clip[:, 360, 0, 0].tolist(), [10, 11])

    def test_lagging_view_aligns_by_time_without_consuming_ahead_or_replaying(self):
        fast, slow = self.attach(), self.attach("browser")
        burst(fast, first=41, count=4)
        burst(slow, first=91, red=61, end=99.83)
        clip, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual(clip.shape, (3, 360, 1152, 3))
        self.assertEqual(meta["ranges"], {"mujoco": [41, 43], "browser": [91, 93]})
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [10, 11, 12])
        self.assertIsNone(self.feeds.incremental(self.turn))
        self.clock.return_value = 100.18
        push(fast, sample(45, 100.17, 14))
        self.assertIsNone(self.feeds.incremental(self.turn))
        self.assertEqual(self.feeds.last, {"mujoco": 43, "browser": 93})
        push(slow, sample(94, 100.0, 64), sample(95, 100.16, 65))
        update, fps = self.feeds.incremental(self.turn)
        self.assertEqual((fps, self.feeds.feed_updates, self.feeds.delivered), (6, 1, 5))
        self.assertEqual(update[:, 0, 0, 0].tolist(), [13, 14])
        self.assertEqual(update[:, 0, 576, 0].tolist(), [64, 65])
        self.assertIsNone(self.feeds.incremental(self.turn))
        self.sleep.assert_not_called()

    def test_held_gapped_future_stale_and_cross_view_skew_are_not_sent(self):
        first, other = self.attach(), self.attach("browser")
        push(first, sample(1, 99.67, 10), sample(2, 100.0, 11))
        cases = {
            "one": (sample(1, 100, 10),),
            "held": (sample(1, 99.82, 10), sample(2, 100, 10, observed=99.82)),
            "held_suffix": (sample(1, 99.66, 9), sample(2, 99.82, 10), sample(3, 100, 10, observed=99.82)),
            "slot_gap": (sample(1, 99.82, 10), sample(3, 100, 11)),
            "time_gap": (sample(1, 99.62, 10), sample(2, 100, 11)),
            "stale": (sample(1, 99.2, 10), sample(2, 99.36, 11)),
            "future": (sample(1, 99.88, 10), sample(2, 100.05, 11)),
            # Latest packets agree but their predecessors differ by 280 ms.
            "misaligned": (sample(1, 99.95, 10), sample(2, 99.99, 11)),
        }
        for name, sequence in cases.items():
            with self.subTest(name=name):
                other.samples.clear()
                push(other, *sequence)
                self.assertIsNone(self.feeds.incremental(self.turn))
        self.preview.assert_not_called()
        self.assertEqual((self.feeds.feed_updates, self.feeds.delivered), (0, 0))
        self.assertEqual(self.feeds.last, {"mujoco": 0, "browser": 0})

    def test_mark_excludes_pre_action_observations_even_in_later_slots(self):
        stream = self.attach()
        burst(stream)
        self.feeds.mark()
        self.clock.return_value = 100.35
        push(stream, sample(4, 100.16, 12, observed=100.0), sample(5, 100.33, 13))
        self.assertIsNone(self.feeds.incremental(self.turn))
        self.clock.return_value = 100.52
        push(stream, sample(6, 100.5, 14))
        rgb, _ = self.feeds.incremental(self.turn)
        self.assertEqual(rgb[:, 0, 0, 0].tolist(), [13, 14])

    def test_mp4_transport_gets_only_time_ordered_opaque_bgra(self):
        burst(self.attach(), count=5)
        payload, meta = self.feeds.take(self.turn, sequence=False, count=5)
        self.assertEqual((payload, meta["mime"]), (b"encoded", "video/mp4"))
        raw, w, h, fps = self.encode.call_args.args
        self.assertEqual((w, h, fps, self.encode.call_args.kwargs), (768, 480, 6, {"frames": 5}))
        bgra = np.frombuffer(raw, dtype=np.uint8).reshape(5, h, w, 4)
        self.assertEqual(bgra[:, 0, 0].tolist(), [[3, 17, t + 10, 255] for t in range(5)])
        self.assertEqual(self.preview.call_args.args[0][:2], (192, 120))

    def test_closed_source_is_immediate_even_when_first_source_is_starved(self):
        self.attach()
        other = self.attach("gazebo")
        other.error = "simulator_not_owned"
        other.done.set()
        with self.assertRaisesRegex(ValueError, "simulator_not_owned"):
            self.feeds.take(self.turn, sequence=True)
        self.sleep.assert_not_called()

    def test_close_during_composition_cannot_repaint_or_encode(self):
        burst(self.attach())
        compose = self.feeds._compose

        def close_during(*args):
            result = compose(*args)
            self.feeds.close()
            return result

        with (
            patch.object(self.feeds, "_compose", side_effect=close_during),
            self.assertRaisesRegex(ValueError, "interrupted"),
        ):
            self.feeds.take(self.turn, sequence=False)
        self.preview.assert_called_once_with(None)
        self.encode.assert_not_called()
        self.assertEqual(self.feeds.delivered, 0)

    def test_late_interrupt_and_action_or_window_change_discard_encoded_result(self):
        stream = self.attach()
        for i, (event, error) in enumerate(
            (
                (self.turn.set, "interrupted"),
                (self.feeds.mark, "stale_video"),
                (lambda: setattr(self.clock, "return_value", 105.0), "stale_video"),
                (stream.done.set, "window_unavailable"),
            )
        ):
            with self.subTest(event=i):
                self.clock.return_value = 100.0 + 2 * i
                self.turn.clear()
                burst(stream, first=3 * i + 1, end=self.clock.return_value)
                self.encode.side_effect = lambda *args, **kwargs: event() or b"late"
                with self.assertRaisesRegex(ValueError, error):
                    self.feeds.take(self.turn, sequence=False)
        self.assertEqual(self.encode.call_count, 4)
        self.assertEqual(self.feeds.delivered, 0)
        self.preview.assert_not_called()

    def test_interruption_from_preview_never_returns_a_clip_to_the_model(self):
        burst(self.attach())
        self.preview.side_effect = lambda _: self.stop.set()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.feeds.incremental(self.turn)
        self.assertEqual((self.feeds.delivered, self.feeds.feed_updates), (0, 0))

    def test_continuous_preview_is_opt_in_and_requires_attached_sources(self):
        other = live_feeds.LiveFeeds(self.stop)
        other.start_preview()
        self.assertIsNone(other._previewer)
        other.close()
        with self.assertRaisesRegex(ValueError, "missing_window"):
            self.feeds.start_preview()
        self.attach()
        self.assertIsNone(self.feeds._previewer)
        self.stop.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.feeds.start_preview()

    def test_preview_advances_while_model_is_busy_without_consuming_or_replaying_its_frames(self):
        stream = self.attach()
        burst(stream)
        queue = Queue()
        self.preview.side_effect = queue.put
        self.feeds.start_preview()
        worker = self.feeds._previewer
        self.feeds.start_preview()
        self.assertIs(worker, self.feeds._previewer)
        w, h, first = queue.get(timeout=2)
        self.assertIsInstance(first, bytes)
        self.assertEqual((w, h, len(first)), (192, 120, 192 * 120 * 3))
        self.assertEqual(self.feeds.last, {"mujoco": 0})
        self.assertEqual((self.feeds.delivered, self.feeds.feed_updates), (0, 0))
        clip, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual(meta["ranges"], {"mujoco": [1, 3]})
        clip.fill(0)
        self.assertEqual(first[:3], bytes([12, 17, 3]))
        # One new observation per tick. No provider call until both have arrived.
        for number in (4, 5):
            now = 100 + (number - 3) / 6
            self.clock.return_value = now
            push(stream, sample(number, now, 9 + number))
            self.assertEqual(queue.get(timeout=2)[2][:3], bytes([9 + number, 17, 3]))
        self.assertEqual(self.feeds.last, {"mujoco": 3})
        extra, fps = self.feeds.incremental(self.turn)
        self.assertEqual(extra[:, 0, 0, 0].tolist(), [13, 14])
        self.assertEqual((fps, self.feeds.delivered, self.feeds.feed_updates), (6, 5, 1))
        self.feeds.close()
        self.assertFalse(worker.is_alive())
        self.assertIsNone(queue.get_nowait())
        self.assertTrue(queue.empty())
        self.encode.assert_not_called()

    def test_preview_uses_complete_time_aligned_scope_or_clears_it(self):
        left = self.attach()
        burst(left, count=4)
        queue = Queue()
        self.preview.side_effect = queue.put
        self.feeds.start_preview()
        self.assertEqual(queue.get(timeout=2)[0], 192)
        right = self.attach("browser")
        burst(right, first=91, red=61, end=99.83)
        # Attachments change the authorized set. The old layout must be cleared.
        self.assertIsNone(queue.get(timeout=2))
        self.feeds.start_preview()
        w, h, preview = queue.get(timeout=2)
        self.assertEqual((w, h), (288, 90))
        self.assertEqual((preview[0], preview[144 * 3]), (12, 63))
        # A lagging right window must never be replaced with a single left view.
        self.clock.return_value = 101.0
        burst(left, first=7, end=101.0)
        self.assertIsNone(queue.get(timeout=2))
        burst(right, first=99, red=71, end=101.0)
        self.assertEqual(queue.get(timeout=2)[2][144 * 3], 73)
        right.done.set()
        self.assertIsNone(queue.get(timeout=2))
        self.feeds._previewer.join(timeout=1)
        self.assertFalse(self.feeds._previewer.is_alive())
        self.assertEqual(self.feeds.last, {"mujoco": 0, "browser": 0})

    def test_preview_discards_composition_interrupted_by_action_and_recovers(self):
        stream = self.attach()
        burst(stream)
        changed = Event()
        original = self.feeds._tile

        def mark_inside_tile(*args, **kwargs):
            result = original(*args, **kwargs)
            if not changed.is_set():
                self.feeds.mark()
                changed.set()
            return result

        queue = Queue()
        self.preview.side_effect = queue.put
        with patch.object(self.feeds, "_tile", side_effect=mark_inside_tile):
            self.feeds.start_preview()
            self.assertTrue(changed.wait(2))
            self.clock.return_value = 100.5
            burst(stream, first=4, red=21, end=100.5)
            self.assertEqual(queue.get(timeout=2)[2][0], 23)
            self.stop.set()
            self.assertIsNone(queue.get(timeout=2))
        self.feeds.close()
        self.assertFalse(self.feeds._previewer.is_alive())
        self.assertTrue(queue.empty())

    def test_slow_or_failed_preview_never_blocks_or_restarts_capture(self):
        burst(self.attach())
        entered, release = Event(), Event()

        def display(frame):
            if frame:
                entered.set()
                release.wait(2)
                raise RuntimeError("display unavailable")

        self.preview.side_effect = display
        self.feeds.start_preview()
        try:
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.feeds.lock.acquire(blocking=False))
            self.feeds.lock.release()
            _, meta = self.feeds.take(self.turn, sequence=True)
            self.assertEqual(meta["frames"], 3)
        finally:
            release.set()
            self.feeds.close()
        self.assertFalse(self.feeds._previewer.is_alive())
        self.preview.assert_called_with(None)
        self.start.assert_called_once()

    def begin_timeline(self, limit=5, keys=("mujoco",)):
        # Most cases drive the sampler at exact synthetic times. One case
        # below also exercises the real worker and its shutdown handshake.
        with patch("skydive.live_feeds.Thread") as worker:
            self.feeds.enable_timeline(limit)
            self.feeds.enable_timeline(limit)
            worker.assert_called_once()
        streams = [self.attach(key) for key in keys]
        for stream in streams:
            burst(stream)
        _, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual((meta["frames"], meta["history_frames"]), (3, 0))
        return streams

    def test_timeline_records_between_dispatches_even_without_a_preview_callback(self):
        stream = self.attach()
        self.feeds.preview = None
        self.feeds.start_preview()
        captured = Event()
        collect = self.feeds._collect

        def tick():
            collect()
            with self.feeds.lock:
                if self.feeds._interval and self.feeds._interval.history:
                    captured.set()

        with patch.object(self.feeds, "_collect", side_effect=tick):
            self.feeds.enable_timeline(5)
            burst(stream)
            self.feeds.take(self.turn, sequence=True)
            self.clock.return_value = 101.0
            burst(stream, first=8, red=40, end=101.0)
            self.assertTrue(captured.wait(2))
            self.assertEqual(self.feeds.last, {"mujoco": 3})
            self.clock.return_value = 103.0
            burst(stream, first=20, red=60, end=103.0)
            clip, meta = self.feeds.take(self.turn, sequence=True, blocking=False)
            self.assertEqual(clip[:, 0, 0, 0].tolist(), [42, 60, 61, 62])
            self.assertEqual(meta["source_offsets_ms"], [0, 1667, 1833, 2000])
            self.assertEqual((meta["source_span_ms"], meta["prior_interval_ms"]), (2000, 3000))
            self.assertEqual((meta["fps"], meta["capture_fps"], meta["history_frames"]), (1.5, 6, 1))
            self.assertEqual(self.feeds.delivered, 7)
            self.feeds.close()
        self.assertIsNone(self.feeds._interval)
        self.assertFalse(self.feeds._collector.is_alive())
        self.assertIsNone(self.feeds._previewer)
        self.preview.assert_not_called()
        self.sleep.assert_not_called()

    def test_timeline_mp4_preserves_app_alignment_and_source_span_at_bounded_playback(self):
        left, right = self.begin_timeline(8, ("mujoco", "browser"))
        self.clock.return_value = 102.0
        burst(left, first=13, red=20, count=4, end=102.0)
        burst(right, first=55, red=30, end=101.83)
        self.feeds._collect()
        self.feeds._collect()  # An unchanged packet is never queued twice.
        self.clock.return_value = 111.0
        burst(left, first=70, red=40, end=111.0)
        burst(right, first=110, red=50, end=110.98)
        self.feeds._collect()  # Overlaps the real-time suffix, so exclude it.
        payload, meta = self.feeds.take(self.turn, sequence=False)
        self.assertEqual(payload, b"encoded")
        self.assertEqual(meta["ranges"], {"mujoco": [15, 72], "browser": [57, 112]})
        self.assertEqual(meta["source_offsets_ms"], [0, 8817, 8983, 9150])
        self.assertEqual((meta["source_span_ms"], meta["playback_ms"]), (9150, 667))
        raw, width, height, fps = self.encode.call_args.args
        self.assertEqual((width, height, fps, self.encode.call_args.kwargs), (1152, 360, 6, {"frames": 4}))
        bgra = np.frombuffer(raw, np.uint8).reshape(4, 360, 1152, 4)
        self.assertEqual(bgra[:, 0, 0, 2].tolist(), [22, 40, 41, 42])
        self.assertEqual(bgra[:, 0, 576, 2].tolist(), [32, 50, 51, 52])
        self.assertEqual(self.feeds.feed_updates, 0)

    def test_timeline_thins_long_intervals_and_releases_obsolete_history(self):
        (stream,) = self.begin_timeline(12)
        for i in range(1, 25):
            self.clock.return_value = 100.0 + i
            burst(stream, first=6 * i + 1, red=3 * i, end=self.clock.return_value)
            self.feeds._collect()
        history = self.feeds._interval.history
        self.assertLessEqual(len(history), 10)
        self.assertLessEqual(len(history) * 1152 * 720 * 3, 32_000_000)
        self.assertTrue(all(t.sampled >= 106 and isinstance(t.rgb, bytes) for t in history))
        self.clock.return_value = 125.0
        burst(stream, first=151, red=80, end=125.0)
        clip, meta = self.feeds.take(self.turn, sequence=True)
        levels = clip[:, 0, 0, 0].tolist()
        self.assertEqual(levels, sorted(set(levels)))
        self.assertEqual(levels[-3:], [80, 81, 82])
        self.assertTrue(3 < len(clip) <= 12)
        self.assertEqual(meta["prior_interval_ms"], 25000)
        self.assertLessEqual(meta["source_span_ms"], 18000)
        self.assertTrue(0.1 <= meta["fps"] <= 12)
        self.assertEqual(meta["frames"], len(meta["source_offsets_ms"]))
        self.assertEqual(self.feeds._interval.history, [])
        self.clock.return_value = 126.0
        burst(stream, first=157, red=90, end=126.0)
        self.feeds._collect()
        self.clock.return_value = 160.0
        burst(stream, first=361, red=100, end=160.0)
        clip, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [100, 101, 102])
        self.assertEqual((meta["history_frames"], meta["prior_interval_ms"]), (0, 35000))

    def test_speech_revision_and_interruption_cannot_reuse_prior_views(self):
        from skydive.steering import Turn

        self.turn = Turn(self.stop, 1, (), generation=2)
        (stream,) = self.begin_timeline()
        self.clock.return_value = 101.0
        burst(stream, first=7, red=20, end=101.0)
        self.feeds._collect()
        self.clock.return_value = 102.0
        burst(stream, first=13, red=30, end=102.0)
        step = Turn(self.stop, 1, (), generation=2)
        clip, _ = self.feeds.take(step, sequence=True)
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [22, 30, 31, 32])
        self.clock.return_value = 103.0
        burst(stream, first=19, red=40, end=103.0)
        self.feeds._collect()
        corrected = Turn(self.stop, 2, (), generation=3)
        self.assertIsNone(self.feeds.take(corrected, sequence=True, blocking=False))
        self.assertIsNone(self.feeds._interval)
        self.clock.return_value = 104.0
        burst(stream, first=25, red=50, end=104.0)
        clip, _ = self.feeds.take(corrected, sequence=True)
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [50, 51, 52])
        self.clock.return_value = 105.0
        burst(stream, first=31, red=60, end=105.0)
        self.feeds._collect()
        corrected.obsolete.set()
        self.feeds._collect()
        self.assertIsNone(self.feeds._interval)
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.feeds.take(corrected, sequence=True)

    def test_mark_mid_collection_scope_expansion_and_replacement_drop_history(self):
        (stream,) = self.begin_timeline()
        self.clock.return_value = 101.0
        burst(stream, first=7, end=101.0)
        tile = self.feeds._tile

        def act(*args):
            self.feeds.mark()
            return tile(*args)

        with patch.object(self.feeds, "_tile", side_effect=act):
            self.feeds._collect()
        self.assertIsNone(self.feeds._interval)
        self.clock.return_value = 102.0
        burst(stream, first=13, end=102.0)
        self.feeds.take(self.turn, sequence=True)
        self.clock.return_value = 103.0
        burst(stream, first=19, end=103.0)
        self.feeds._collect()
        right = self.attach("browser")
        self.assertIsNone(self.feeds._interval)
        self.clock.return_value = 104.0
        for source in (stream, right):
            burst(source, first=25, end=104.0)
        clip, meta = self.feeds.take(self.turn, sequence=True)
        self.assertEqual((clip.shape, meta["history_frames"]), ((3, 360, 1152, 3), 0))
        self.feeds.sources["browser"] = video.WindowVideo("browser", browser_pid=999)
        with self.assertRaisesRegex(ValueError, "selected_window_changed"):
            self.feeds.take(self.turn, sequence=True, blocking=False)
        self.assertIsNone(self.feeds._interval)

    def test_history_alone_cannot_satisfy_a_take_and_codex_updates_are_always_pairs(self):
        for invalid in (False, 2, 13, 5.0):
            with self.assertRaisesRegex(ValueError, "invalid_frames"):
                self.feeds.enable_timeline(invalid)
        (stream,) = self.begin_timeline()
        self.clock.return_value = 101.0
        burst(stream, first=7, red=30, end=101.0)
        self.feeds._collect()
        self.clock.return_value = 102.0
        self.assertIsNone(self.feeds.take(self.turn, sequence=True, blocking=False))
        burst(stream, first=13, red=40, end=102.0)
        clip, fps = self.feeds.incremental(self.turn)
        self.assertEqual((len(clip), fps, self.feeds.feed_updates), (2, 6, 1))
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [41, 42])
        self.assertIsNone(self.feeds._interval)

    def test_speech_during_mp4_encoding_discards_packets_queued_before_interruption(self):
        (stream,) = self.begin_timeline()
        self.clock.return_value = 101.0
        burst(stream, first=7, end=101.0)

        def interrupt(*args, **kwargs):
            self.clock.return_value = 101.5
            burst(stream, first=10, red=40, end=101.5)
            self.turn.set()
            return b"stale"

        self.encode.side_effect = interrupt
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.feeds.take(self.turn, sequence=False)
        corrected = Event()
        self.assertIsNone(self.feeds.take(corrected, sequence=True, blocking=False))
        self.clock.return_value = 102.0
        burst(stream, first=13, red=50, end=102.0)
        clip, meta = self.feeds.take(corrected, sequence=True)
        self.assertEqual(clip[:, 0, 0, 0].tolist(), [50, 51, 52])
        self.assertEqual(meta["history_frames"], 0)

    def test_invalid_counts_empty_scope_timeout_and_stop_fail_closed(self):
        for count in (1, 6, False, 2.0, "3"):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "invalid_frames"):
                self.feeds.take(self.turn, sequence=True, count=count)
        with self.assertRaisesRegex(ValueError, "missing_window"):
            self.feeds.incremental(self.turn)
        self.attach()
        self.sleep.side_effect = lambda _: setattr(self.clock, "return_value", 110.0)
        with self.assertRaisesRegex(ValueError, "video_timeout"):
            self.feeds.take(self.turn, sequence=True)
        self.sleep.side_effect = lambda _: self.stop.set()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.feeds.take(self.turn, sequence=True)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.attach("browser")
        self.start.assert_called_once()
        self.preview.assert_not_called()
