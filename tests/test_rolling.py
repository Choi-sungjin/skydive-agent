"""Overlapped video requests use isolated synthetic packets, never a real provider."""
from threading import Event, current_thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import frame_media, live, native_apps, rolling
from skydive.steering import Steering


def packet(serial):
    meta = dict(realtime=True, frames=2, fps=6, age_ms=20, ranges={"browser": [serial, serial + 1]})
    return f"private clip {serial}".encode(), meta


class RollingTests(TestCase):
    def setUp(self):
        self.first = packet(1)
        self.latest = packet(10)
        self.journal = []
        self.capture = Mock(return_value=self.latest)
        self.motion = Mock(return_value=0.01)
        self.turn = Event()
        self.started = Event()
        self.stop = Event()
        self.workers = []
        for name, value in (("FIRST_CHECK", 0.02), ("CHECK_INTERVAL", 0.005)):
            item = patch.object(rolling, name, value)
            item.start()
            self.addCleanup(item.stop)

    def invoke(self, request, stop, fresh):
        self.workers.append(current_thread())
        stop.media_sent()
        if fresh:
            self.assertTrue(self.started.wait(1))
            self.assertIs(request, self.latest)
            return "current"
        self.started.set()
        self.assertIs(request, self.first)
        self.assertTrue(stop.wait(2))
        self.stop.set()
        return "late"

    def decide(self, profile="claude-team", invoke=None):
        return rolling.decide(
            profile, self.turn, self.first, invoke=invoke or self.invoke,
            capture=self.capture, changed=self.motion, journal=self.journal,
        )

    def tearDown(self):
        for worker in self.workers:
            self.assertFalse(worker.is_alive())

    def test_cloud_race_sends_new_video_and_uses_only_one_reply(self):
        self.assertEqual(self.decide(), ("current", self.latest[1]))
        self.assertTrue(self.stop.is_set())
        self.motion.assert_called_once()
        self.capture.assert_called_once()
        self.assertFalse(self.turn.is_set())
        entry, = self.journal
        self.assertTrue(entry["fresh"] and entry["sent"] and entry["replied"] and entry["selected"])
        self.assertFalse(entry["superseded"])
        self.assertEqual(entry["ranges"], self.latest[1]["ranges"])
        self.assertNotIn("private", str(entry))
        self.assertNotIn("current", str(entry))

    def test_old_response_first_cancels_alternate_and_preserves_old_receipt(self):
        def answer(request, stop, fresh):
            self.workers.append(current_thread())
            stop.media_sent()
            if not fresh:
                self.assertTrue(self.started.wait(1))
                return "first"
            self.started.set()
            self.assertTrue(stop.wait(1))
            self.stop.set()
            raise ValueError("cancelled")

        self.assertEqual(self.decide("grok", answer), ("first", self.first[1]))
        self.assertTrue(self.stop.is_set())
        entry, = self.journal
        self.assertTrue(entry["fresh"] and entry["sent"])
        self.assertFalse(entry["replied"] or entry["selected"])

    def test_one_serial_replacement_for_local_or_large_cloud_scene_change(self):
        def answer(request, stop, fresh):
            if fresh:
                self.assertTrue(self.stop.is_set(), "Serial dispatch must join the prior request")
                stop.media_sent()
                return "current"
            return self.invoke(request, stop, fresh)

        for profile in (*frame_media.LOCALS, "gemini-first"):
            with self.subTest(profile=profile):
                self.stop.clear()
                self.motion.return_value = 0.01 if profile in frame_media.LOCALS else 0.2
                self.assertEqual(self.decide(profile, answer), ("current", self.latest[1]))
                self.assertTrue(self.journal[-1]["superseded"])
        self.assertEqual(self.capture.call_count, 3)

    def test_static_window_never_spends_an_extra_request(self):
        self.motion.side_effect = lambda: self.started.set() or 0.0

        def answer(request, stop, fresh):
            self.assertTrue(self.started.wait(1))
            return "original"

        self.assertEqual(self.decide(invoke=answer), ("original", self.first[1]))
        self.capture.assert_not_called()
        self.assertFalse(self.journal[0]["fresh"])

    def test_short_response_needs_no_refresh(self):
        with patch.object(rolling, "FIRST_CHECK", 5):
            self.assertEqual(self.decide(invoke=lambda *args: "quick"), ("quick", self.first[1]))
        self.motion.assert_not_called()
        self.capture.assert_not_called()

    def test_motion_waits_for_genuine_fresh_samples_without_busy_retry(self):
        self.capture.side_effect = [None, self.latest]
        self.assertEqual(self.decide(), ("current", self.latest[1]))
        self.assertEqual(self.capture.call_count, 2)

    def test_token_cancellation_interrupts_both_transports(self):
        steering = Steering(Event())
        self.turn = steering.begin(float("inf"))

        def answer(request, stop, fresh):
            if fresh:
                steering.speaking()
            return self.invoke(request, stop, fresh)

        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            self.decide(invoke=answer)
        self.assertTrue(self.stop.is_set())
        self.assertFalse(steering.commit(self.turn))
        self.assertFalse(self.journal[0]["selected"])

    def test_revocation_during_capture_prevents_second_upload(self):
        self.capture.side_effect = lambda: self.turn.set() or self.latest
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            self.decide()
        self.assertTrue(self.stop.is_set())
        self.assertFalse(self.journal[0]["fresh"])

    def test_stale_or_replaced_video_fails_closed(self):
        self.latest[1]["age_ms"] = 1000
        with self.assertRaisesRegex(ValueError, "^stale_video$"):
            self.decide()
        self.capture.side_effect = ValueError("selected_window_changed")
        with self.assertRaisesRegex(ValueError, "^selected_window_changed$"):
            self.decide()
        self.assertTrue(all(not entry["fresh"] for entry in self.journal))

    def test_disallowed_tool_or_model_drift_cannot_hide_behind_faster_reply(self):
        for error in ("unexpected_provider_tool", "model_not_confirmed", "quota"):
            def invoke(request, stop, fresh):
                result = self.invoke(request, stop, fresh)
                if not fresh:
                    raise ValueError(error)
                return result

            with self.subTest(error=error), self.assertRaisesRegex(ValueError, f"^{error}$"):
                self.decide(invoke=invoke)

    def test_old_automatic_window_is_never_reopened_for_a_visual_update(self):
        run = SimpleNamespace(
            automatic=True, scope=SimpleNamespace(frames=True), active="w1",
            vision=Mock(metadata=self.first[1]), planner=SimpleNamespace(session=None),
            windows={"w1": object()}, guard=Mock(), model_id="", rolling=self.journal,
            agent="claude-team",
        )
        run.vision.motion.return_value = 0.03
        run.vision.poll.return_value = self.latest

        def respond(name, text, media, stop, **kw):
            return self.invoke(self.first, stop, False), "test"

        with patch.object(frame_media, "ask", side_effect=respond), \
                patch("skydive.live.desktop.current_window", return_value=object()), \
                self.assertRaisesRegex(live.Fault, "^foreground_changed$"):
            live.LiveRun._visual_request(run, "inspect", {}, self.first[0], self.turn)
        run.vision.poll.assert_not_called()
        run.vision.read.assert_not_called()

    def test_same_profile_uses_latest_single_window_video_and_updated_metadata(self):
        run = SimpleNamespace(
            automatic=True, scope=SimpleNamespace(frames=True), active="browser",
            vision=Mock(metadata=self.first[1], target=("browser", 25, None, None)),
            planner=SimpleNamespace(session=None), browser=Mock(active=True), guard=Mock(),
            windows={}, model_id="test", rolling=self.journal, agent="grok",
        )
        run.vision.motion.return_value = 0.03
        run.vision.poll.return_value = self.latest
        run.browser.process_id.return_value = 25

        def respond(name, text, media, stop, **kw):
            self.assertEqual(name, "grok")
            if media == self.latest[0]:
                self.assertIn("[10,11]", text)
                self.assertNotIn("[1,2]", text)
                return self.invoke(self.latest, stop, True), "test"
            return self.invoke(self.first, stop, False), "test"

        with patch.object(frame_media, "ask", side_effect=respond):
            result = live.LiveRun._visual_request(run, "inspect", {"video": self.first[1]},
                                                  self.first[0], self.turn)
        self.assertEqual(result, ("current", "test"))
        self.assertIs(run.vision.metadata, self.latest[1])
        run.vision.poll.assert_called_once_with(self.turn)
        run.vision.read.assert_not_called()
        run.browser.bring_front.assert_not_called()

    def test_native_timeline_offsets_reflect_the_winning_packet(self):
        self.first[1].update(history_frames=1, source_offsets_ms=[0, 234, 401], frames=3)
        self.latest[1].update(history_frames=1, source_offsets_ms=[0, 578, 745], frames=3)
        run = SimpleNamespace(
            stopped=Event(), control=None, scope=SimpleNamespace(frames=True, goal="watch continuously"),
            vision=SimpleNamespace(frames=3), planner=SimpleNamespace(session=None, turns=0),
            agent="claude-personal", guard=Mock(), model_id="",
        )
        operator = native_apps.NativeOperator(Mock(), run)
        operator.feeds = Mock(sources={"browser": SimpleNamespace(count=12)})
        operator.feeds.motion.return_value = 0.03
        operator.feeds.take.return_value = self.latest
        prompt = ("Time offsets (milliseconds) in the original feed, ordered oldest to newest: "
                  "[0, 234, 401]. They are not evenly spaced; rely on the last frames for the present.\n"
                  "Owner question")

        def respond(name, text, media, stop, **kw):
            self.assertEqual(name, run.agent)
            self.assertIn("Owner question", text)
            if media == self.latest[0]:
                self.assertIn("[0, 578, 745]", text)
                self.assertNotIn("234", text)
                return self.invoke(self.latest, stop, True), "test"
            return self.invoke(self.first, stop, False), "test"

        with patch.object(frame_media, "ask", side_effect=respond):
            answer = operator._ask(run, prompt, *self.first, self.turn, {})
        self.assertEqual(answer, "current")
        self.assertEqual(self.first[1], self.latest[1])
        self.assertEqual(operator.metrics()["updates"], 0)
        self.assertEqual(operator.metrics()["visual_refresh"],
                         dict(attempts=1, sent=1, replied=1, selected=1))
        self.assertTrue(operator.rolling[0]["selected"])
        run.control = Steering(run.stopped)
        operator.display(run)
        self.assertEqual(run.control.live_updates, 1)

    def test_continuous_peer_recycles_with_a_surviving_primary_and_four_send_cap(self):
        frames = [packet(9), packet(15), packet(21)]
        self.capture.side_effect = frames
        release, primary, peers = Event(), Event(), []

        def invoke(request, stop, fresh):
            self.workers.append(current_thread())
            if not fresh:
                primary.set()
                self.assertTrue(release.wait(2))
                self.assertFalse(stop.is_set())
                return "anchor"
            self.assertTrue(primary.wait(1))
            self.assertTrue(all(not w.is_alive() for w in peers))
            self.assertIs(request, frames[len(peers)])
            peers.append(current_thread())
            stop.media_sent()
            if len(peers) == 3:
                release.set()
            self.assertTrue(stop.wait(1))
            raise ValueError("cancelled")

        self.assertEqual(len(rolling.RECHECK_DELAYS), 2)
        with patch.object(rolling, "RECHECK_DELAYS", (0.03, 0.03)):
            result = rolling.decide(
                "gemini-second", self.turn, self.first, invoke=invoke, capture=self.capture,
                changed=self.motion, journal=self.journal, continuous=True,
            )
        self.assertEqual(result, ("anchor", self.first[1]))
        self.assertEqual(len(self.workers), 4)
        self.assertFalse(self.journal[0]["selected"])
        self.assertEqual(rolling.summary(self.journal),
                         dict(attempts=3, sent=3, replied=0, selected=0))
        reports = self.journal[0]["refreshes"]
        self.assertEqual([r["ranges"] for r in reports], [f[1]["ranges"] for f in frames])
        self.assertTrue(all(r["sent"] and not r["replied"] for r in reports))

    def test_retired_peer_cannot_send_a_late_answer_after_a_scene_cut(self):
        primary, peer = Event(), Event()
        self.motion.side_effect = [0.02, 0.5]
        self.capture.side_effect = [packet(5), self.latest]

        def invoke(request, stop, fresh):
            if not fresh:
                self.assertTrue(stop.wait(2))
                primary.set()
                return "old primary"
            if request is self.latest:
                self.assertTrue(primary.is_set() and peer.is_set())
                return "new scene"
            self.assertTrue(stop.wait(1))
            peer.set()
            return "old peer"

        with patch.object(rolling, "RECHECK_DELAYS", (0.03, 0.03)):
            result = rolling.decide(
                "gemini-second", self.turn, self.first, invoke=invoke, capture=self.capture,
                changed=self.motion, journal=self.journal, continuous=True,
            )
        self.assertEqual(result, ("new scene", self.latest[1]))
        self.assertEqual(self.capture.call_count, 2)
        self.assertTrue(self.journal[0]["superseded"])
        self.assertTrue(self.journal[0]["selected"])

    def test_transient_secondary_failure_does_not_preempt_primary(self):
        def answer(request, stop, fresh):
            if fresh:
                self.started.set()
                raise ValueError("provider_unavailable")
            self.assertTrue(self.started.wait(1))
            self.assertFalse(stop.wait(0.03))
            return "stable"

        self.assertEqual(self.decide(invoke=answer), ("stable", self.first[1]))
        self.assertFalse(self.journal[0]["selected"])
