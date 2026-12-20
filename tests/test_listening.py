"""Offline streaming tests. No microphone, model download, audio playback or subprocess."""
from contextlib import ExitStack
from importlib.util import find_spec
from io import BytesIO
import json
import os
import struct
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import listening, voice


RATE = 16000
HEADER = b'{"ok":true,"format":"f32le","rate":16000}\n'
ZERO = bytes(320 * 4)
QUIET = struct.pack("<f", 0.0002) * 320
LOUD = struct.pack("<ff", .04, -.04) * 160


@skipUnless(find_spec("numpy"), "NumPy is needed for offline PCM processing")
class GateTests(TestCase):
    def test_worker_requires_an_explicit_renewal_every_minute(self):
        # Simulate three minutes of actual 20 ms PCM blocks without wall-clock
        # sleeps. Exactly two one-byte grants precede the parent's disconnect.
        minute = QUIET * (50 * 60)
        self.assertEqual(listening.IDLE_SECONDS, 60)
        events = []
        read, write = os.pipe()
        with os.fdopen(read, "rb") as source, os.fdopen(write, "wb", buffering=0) as grant, \
                patch.object(voice, "_load_whisper") as load, patch.object(voice, "_transcribe_pcm") as decode:
            def emit(kind, text=""):
                events.append(kind)
                if kind == "idle":
                    if events.count("idle") <= 2:
                        grant.write(b"+")
                    else:
                        grant.close()

            listening._worker(BytesIO(HEADER + minute * 3), emit, renewal=source.fileno())
        self.assertEqual(events, ["loaded", "ready", "idle", "idle", "idle"])
        load.assert_called_once_with(streaming=True)
        decode.assert_not_called()

    def test_idle_renewal_does_not_disable_digital_zero_guard(self):
        events = []
        read, write = os.pipe()
        with os.fdopen(read, "rb") as source, os.fdopen(write, "wb", buffering=0) as grant, \
                patch.object(voice, "_load_whisper"), patch.object(voice, "_transcribe_pcm") as decode:
            grant.write(b"+")
            listening._worker(BytesIO(HEADER + QUIET * 3000 + ZERO * 150),
                              lambda *event: events.append(event), renewal=source.fileno())
        self.assertEqual(events, [("loaded",), ("ready",), ("idle",), ("error", "microphone_silent")])
        decode.assert_not_called()

    @staticmethod
    def harmonic(amplitude):
        import numpy as np
        t = np.arange(320) / RATE
        samples = (np.sin(2 * np.pi * 300 * t) + .7 * np.sin(2 * np.pi * 600 * t))
        return (amplitude * samples).astype("<f4").tobytes()

    def test_quiet_articulated_voice_uses_longer_preroll_after_calibration(self):
        gate = listening._Gate(RATE)
        for _ in range(60):
            self.assertEqual(gate.feed(QUIET), (None, None))
        soft = [self.harmonic(a) for a in (.0022, .003, .0027)] * 3
        changes = [gate.feed(block)[0] for block in soft]
        self.assertEqual(changes, [None, None, "speech_start"] + [None] * 6)
        for _ in range(25):
            event, pcm = gate.feed(QUIET)
        self.assertEqual(event, "phrase")
        self.assertEqual(pcm, QUIET * 27 + b"".join(soft) + QUIET * 25)
        self.assertFalse(gate.soft)
        self.assertFalse(gate.lead)
        self.assertFalse(gate.band_levels)

    def test_soft_path_does_not_treat_stationary_noise_as_voice(self):
        import numpy as np
        random = np.random.default_rng(23)
        t = np.arange(320) / RATE
        for kind, blocks in [
            ("tone", [(.003 * np.sin(2 * np.pi * 440 * t)).astype("<f4").tobytes()] * 70),
            ("harmonics", [self.harmonic(.003)] * 70),
            ("hiss", [random.normal(scale=.003, size=320).astype("<f4").tobytes() for _ in range(70)]),
            ("pulse", [self.harmonic(.003)] * 2 + [QUIET] * 70),
        ]:
            with self.subTest(kind=kind):
                gate = listening._Gate(RATE)
                for block in [QUIET] * 60 + blocks:
                    self.assertEqual(gate.feed(block), (None, None))

    def test_low_level_path_requires_prior_quiet_and_signal_above_background(self):
        soft = [self.harmonic(a) for a in (.0022, .003, .0027)] * 3
        for background in [[], [struct.pack("<f", .0013) * 320] * 60]:
            gate = listening._Gate(RATE)
            for block in background + soft:
                self.assertEqual(gate.feed(block), (None, None))

    def test_endpoint_accelerates_only_confident_short_phrases(self):
        quiet_voice = [self.harmonic(v) for v in (.0022, .003, .0027)] * 6
        noisy = struct.pack("<f", .002) * 320
        cases = [
            ("short", [LOUD] * 20, 16),
            ("soft", [QUIET] * 60 + quiet_voice, 19),
            ("fragment", [LOUD] * 8, 25),
            ("hesitation", [LOUD] * 20 + [QUIET] * 10 + [LOUD] * 15, 25),
            ("long", [LOUD] * 80, 25),
            ("noisy", [noisy] * 60 + [LOUD] * 20, 25),
        ]
        for kind, blocks, pause in cases:
            with self.subTest(kind=kind):
                gate = listening._Gate(RATE)
                events = [gate.feed(block)[0] for block in blocks + [QUIET] * (pause - 1)]
                self.assertEqual(list(filter(None, events)), ["speech_start"])
                self.assertEqual(gate.feed(QUIET)[0], "phrase")

    def test_short_in_word_gaps_preserve_one_utterance(self):
        gate = listening._Gate(RATE)
        blocks = [LOUD] * 16 + [QUIET] * 9 + [LOUD] * 15 + [QUIET] * 16
        events = [gate.feed(block) for block in blocks]
        self.assertEqual([event for event, _ in events if event], ["speech_start", "phrase"])
        self.assertEqual(events[-1][1], b"".join(blocks))

    @skipUnless(find_spec("av"), "PyAV is needed for local recognition")
    def test_language_choice_does_not_supply_any_expected_words(self):
        with self.assertRaisesRegex(ValueError, "invalid_language"):
            listening.Listener(None, language="unknown")
        model = Mock()
        model.transcribe.return_value = ([], None)
        for language in ("ko", "en"):
            with self.assertRaisesRegex(ValueError, "no_speech"):
                voice._transcribe_pcm(RATE, LOUD * 40, model=model, language=language)
            _, options = model.transcribe.call_args
            self.assertEqual(options["language"], language)
            self.assertIsNone(options["hotwords"])

    @skipUnless(find_spec("av"), "PyAV is needed for local recognition")
    def test_quiet_phrase_has_bounded_gain_and_still_requires_vad(self):
        import numpy as np
        model = Mock()
        model.transcribe.return_value = ([], None)
        quiet = bytearray(self.harmonic(.006) * 40)
        original = bytes(quiet)
        with self.assertRaisesRegex(ValueError, "^no_speech$"):
            voice._transcribe_pcm(RATE, quiet, model=model)
        args, options = model.transcribe.call_args
        self.assertTrue(options["vad_filter"])
        self.assertEqual(options["vad_parameters"]["min_speech_duration_ms"], 90)
        np.testing.assert_allclose(args[0], np.frombuffer(original, dtype="<f4") * 8)
        self.assertEqual(quiet, original)
        for block in (ZERO, QUIET, self.harmonic(.001)):
            with self.assertRaisesRegex(ValueError, "^no_speech$"):
                voice._transcribe_pcm(RATE, block * 40, model=model)
        model.transcribe.assert_called_once()

    def test_digital_zero_stops_at_three_seconds_and_resets_on_any_signal(self):
        gate = listening._Gate(RATE)
        for _ in range(149):
            self.assertEqual(gate.feed(ZERO), (None, None))
        self.assertEqual(gate.feed(ZERO[:-4] + struct.pack("<f", 1e-24)), (None, None))
        for _ in range(149):
            self.assertEqual(gate.feed(ZERO), (None, None))
        self.assertEqual(gate.feed(ZERO), ("error", "microphone_silent"))

    def test_silent_input_closes_without_starting_recognition(self):
        events = []
        with patch.object(voice, "_load_whisper"), patch.object(voice, "_transcribe_pcm") as decode:
            listening._worker(BytesIO(HEADER + ZERO * 150), lambda *args: events.append(args))
        self.assertEqual(events, [("loaded",), ("ready",), ("error", "microphone_silent")])
        decode.assert_not_called()

    def test_room_noise_and_an_isolated_click_do_not_trigger_speech(self):
        gate = listening._Gate(RATE)
        self.assertEqual(gate.feed(LOUD), (None, None))
        for _ in range(50 * listening.IDLE_SECONDS - 2):
            self.assertEqual(gate.feed(QUIET), (None, None))
        self.assertEqual(gate.feed(QUIET), ("idle", None))

    def test_onset_preroll_endpoint_and_repeated_phrases(self):
        gate = listening._Gate(RATE)
        for _ in range(2):
            for block in [QUIET] * 15 + [LOUD] * 2:
                self.assertEqual(gate.feed(block), (None, None))
            self.assertEqual(gate.feed(LOUD), ("speech_start", None))
            for block in [LOUD] * 10 + [QUIET] * 24:
                self.assertEqual(gate.feed(block), (None, None))
            event, pcm = gate.feed(QUIET)
            self.assertEqual(event, "phrase")
            self.assertEqual(pcm, QUIET * 9 + LOUD * 13 + QUIET * 25)
            self.assertIsNone(gate.audio)
            self.assertFalse(gate.lead)

    def test_reject_short_bursts_and_bound_long_utterances(self):
        gate = listening._Gate(RATE)
        for block in [LOUD] * 3 + [QUIET] * 25:
            event, pcm = gate.feed(block)
        self.assertEqual((event, pcm), ("no_speech", None))
        for _ in range(50 * voice.MAX_SECONDS):
            event, pcm = gate.feed(LOUD)
        self.assertEqual(event, "phrase")
        self.assertEqual(len(pcm), 4 * RATE * voice.MAX_SECONDS)
        with self.assertRaisesRegex(ValueError, "microphone_unavailable"):
            gate.feed(struct.pack("<f", float("nan")) * 320)
        with self.assertRaisesRegex(ValueError, "microphone_unavailable"):
            gate.feed(b"short")

    def test_same_model_reused_and_no_pcm_retained_between_phrases(self):
        events, retained = [], []
        complete = Event()
        model = object()

        def emit(event, text=""):
            events.append((event, text))
            if event in ("text", "no_speech"):
                complete.set()

        def transcribe(rate, pcm, **kwargs):
            self.assertIs(kwargs["model"], model)
            self.assertEqual(rate, RATE)
            retained.append(pcm)
            if len(retained) == 1:
                raise ValueError("no_speech")
            return "  두 번째\n요청 "

        phrase = LOUD * 20 + QUIET * 25

        class SyntheticInput(BytesIO):
            def read(self, size):
                if self.tell() - len(HEADER) in (len(phrase), 2 * len(phrase)):
                    if not complete.wait(2):
                        raise AssertionError("decoder stalled")
                    complete.clear()
                return super().read(size)

        with patch.object(voice, "_load_whisper", return_value=model) as load, \
                patch.object(voice, "_transcribe_pcm", side_effect=transcribe):
            listening._worker(SyntheticInput(HEADER + phrase * 2 + ZERO * 150), emit)
        load.assert_called_once_with(streaming=True)
        self.assertEqual(events[:6], [("loaded", ""), ("ready", ""), ("speech_start", ""),
                                     ("no_speech", ""), ("speech_start", ""), ("text", "두 번째 요청")])
        self.assertTrue(all(not any(data) for data in retained))


class ListenerTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(voice, "DICTATE", Mock(is_file=Mock(return_value=True))))
        self.model = stack.enter_context(patch.object(voice, "_model", return_value="local"))
        self.worker = Mock(stdin=None)
        self.capture = Mock(stdout=None)
        self.worker.poll.return_value = self.capture.poll.return_value = None
        read, write = os.pipe()
        self.worker.stdout = stack.enter_context(os.fdopen(read, "rb", buffering=0))
        self.writer = stack.enter_context(os.fdopen(write, "wb", buffering=0))
        self.worker.kill.side_effect = self.writer.close
        self.spawn = stack.enter_context(patch("subprocess.Popen", side_effect=[self.worker, self.capture]))
        self.events = []
        self.ready = Event()

        def callback(event, text):
            self.events.append((event, text))
            if event == "ready":
                self.ready.set()

        self.listener = listening.Listener(callback)
        self.addCleanup(self.listener.stop)

    def send(self, *events):
        for event, text in events:
            self.writer.write(json.dumps(dict(event=event, text=text)).encode() + b"\n")

    def test_ready_handoff_keeps_exact_worker_and_capture(self):
        self.send(("loaded", ""), ("ready", ""))
        self.listener.start()
        self.assertTrue(self.ready.wait(2))
        followups = []
        self.assertTrue(self.listener.handoff(lambda *event: followups.append(event)))
        self.assertEqual(followups, [("ready", "")])
        self.send(("speech_start", ""), ("text", "다음 요청"), ("idle", ""))
        self.assertTrue(self.listener.closed.wait(2))
        self.assertEqual(self.events, [("ready", "")])
        self.assertEqual(followups, [("ready", ""), ("speech_start", ""), ("text", "다음 요청"),
                                     ("no_speech", ""), ("closed", "")])
        self.assertEqual(self.spawn.call_count, 2)
        self.worker.wait.assert_called_once()
        self.capture.wait.assert_called_once()

    def test_authorized_idle_keeps_same_capture_then_inactive_job_expires(self):
        replies = []

        def spawn(argv, **options):
            if "--worker" in argv:
                fd = int(options["env"]["SKYDIVE_IDLE_FD"])
                self.assertEqual(options["pass_fds"], (fd,))
                reader = os.dup(fd)
                self.addCleanup(os.close, reader)
                replies.append(reader)
                return self.worker
            self.assertNotIn("SKYDIVE_IDLE_FD", options["env"])
            self.assertFalse(options["pass_fds"])
            return self.capture

        self.spawn.side_effect = spawn
        active = Mock(side_effect=[True, True, False])
        self.assertTrue(self.listener.during_job(active))
        self.send(("loaded", ""), ("ready", ""), ("idle", ""), ("idle", ""),
                  ("speech_start", ""), ("text", "이제 바꿔 줘"), ("idle", ""))
        self.listener.start()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(os.read(replies[0], 128), b"++")
        self.assertEqual(active.call_count, 3)
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.events, [("ready", ""), ("speech_start", ""), ("text", "이제 바꿔 줘"),
                                       ("no_speech", ""), ("closed", "")])

    def test_idle_permission_never_transfers_to_another_consumer(self):
        self.listener._emit("ready")
        self.assertFalse(self.listener._active_job())
        self.assertTrue(self.listener.during_job(lambda: True))
        self.assertTrue(self.listener._active_job())
        self.assertFalse(self.listener.during_job(lambda: True))
        self.assertTrue(self.listener.hold())
        self.assertFalse(self.listener._active_job())
        self.assertTrue(self.listener.handoff(Mock()))
        self.assertFalse(self.listener._active_job())
        self.assertTrue(self.listener.during_job(Mock(side_effect=RuntimeError("lost owner"))))
        self.assertFalse(self.listener._active_job())
        self.listener.stop()
        self.assertFalse(self.listener.during_job(lambda: True))

    def test_renewal_fails_closed_without_ack(self):
        self.assertFalse(listening._renewed(None))
        with patch("skydive.listening.select.select", return_value=([], [], [])):
            self.assertFalse(listening._renewed(42))

    def test_hold_inside_callback_preserves_overlapping_and_later_utterances(self):
        first, live = [], []

        def on_initial(event, text):
            first.append((event, text))
            if event == "text":
                first.append(listener.hold())

        listener = listening.Listener(on_initial)
        self.addCleanup(listener.stop)
        listener._emit("ready")
        listener._emit("speech_start")
        listener._emit("speech_start")  # next phrase begins before the first is decoded
        listener._emit("text", "첫 작업")
        listener._emit("text", "그다음 작업")
        listener._emit("speech_start")
        listener._emit("no_speech")
        listener._emit("speech_start")
        self.assertEqual(first, [("ready", ""), ("speech_start", ""), ("speech_start", ""),
                                 ("text", "첫 작업"), True])
        self.assertTrue(listener.handoff(lambda *event: live.append(event)))
        listener._emit("text", "취소")
        self.assertEqual(live, [("ready", ""), ("speech_start", ""), ("text", "그다음 작업"),
                                ("speech_start", ""), ("no_speech", ""), ("speech_start", ""),
                                ("text", "취소")])
        self.spawn.assert_not_called()

    def test_no_handoff_before_ready_or_after_cancel_and_drop_held_text(self):
        target = Mock()
        self.assertFalse(self.listener.hold())
        self.assertFalse(self.listener.handoff(target))
        self.listener._emit("ready")
        self.assertTrue(self.listener.hold())
        self.listener._emit("text", "비공개")
        self.listener.stop()
        self.assertFalse(self.listener.handoff(target))
        self.listener._emit("text", "뒤늦은 응답")
        self.assertEqual(self.events, [("ready", "")])
        self.assertIsNone(self.listener._held)
        target.assert_not_called()

    def test_failed_or_overflowed_handoff_cannot_replay_pending_text(self):
        for error in ("failed", "overflow"):
            with self.subTest(error=error):
                old, new = Mock(), Mock()
                listener = listening.Listener(old)
                self.addCleanup(listener.stop)
                listener._emit("ready")
                self.assertTrue(listener.hold())
                listener._emit("text", "비공개")
                if error == "failed":
                    listener._emit("error", "microphone_silent")
                    old.assert_called_with("error", "microphone_silent")
                else:
                    for _ in range(16):
                        listener._emit("speech_start")
                    old.assert_called_with("error", "recognizer_busy")
                self.assertFalse(listener.handoff(new))
                self.assertIsNone(listener._held)
                self.assertNotIn("비공개", str(old.call_args_list))
                new.assert_not_called()

    def test_broken_new_consumer_stops_before_receiving_held_content(self):
        target = Mock(side_effect=RuntimeError("consumer closed"))
        self.listener._emit("ready")
        self.listener.hold()
        self.listener._emit("text", "비공개")
        self.assertFalse(self.listener.handoff(target))
        target.assert_called_once_with("ready", "")
        self.assertFalse(self.listener.handoff(Mock()))

    def test_start_repeated_results_and_silence_end(self):
        self.send(("loaded", ""), ("ready", ""), ("speech_start", ""), ("text", "첫 지시"),
                  ("speech_start", ""), ("text", "두 번째 지시"), ("idle", ""))
        self.listener.start()
        self.listener.start()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(self.events, [("ready", ""), ("speech_start", ""), ("text", "첫 지시"),
                                       ("speech_start", ""), ("text", "두 번째 지시"),
                                       ("no_speech", ""), ("closed", "")])
        worker, capture = self.spawn.call_args_list
        self.assertEqual(worker.args[0][-1], "--worker")
        self.assertEqual(capture.args[0], [voice.DICTATE, "--stream"])
        self.assertEqual(worker.kwargs["env"]["HF_HUB_OFFLINE"], "1")
        self.assertNotIn("첫 지시", str(self.spawn.call_args_list))
        self.worker.wait.assert_called_once()
        self.capture.wait.assert_called_once()

    def test_stop_while_decoder_waits_is_idempotent(self):
        self.send(("loaded", ""), ("ready", ""))
        self.listener.start()
        self.assertTrue(self.ready.wait(3))
        self.listener.stop()
        self.listener.stop()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(self.events, [("ready", ""), ("closed", "")])
        self.worker.kill.assert_called()
        self.capture.kill.assert_called()
        self.capture.wait.assert_called_once()

    def test_silent_hardware_reports_before_close(self):
        self.send(("loaded", ""), ("ready", ""), ("error", "microphone_silent"))
        self.listener.start()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(self.events, [("ready", ""), ("error", "microphone_silent"), ("closed", "")])

    def test_bad_worker_or_missing_model_cannot_start_capture(self):
        self.send(("error", "private diagnostic"))
        self.listener.start()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(self.events, [("error", "recognition_failed"), ("closed", "")])
        self.spawn.assert_called_once()
        self.model.return_value = None
        listener = listening.Listener(lambda *pair: self.events.append(pair)).start()
        self.assertTrue(listener.closed.wait(3))
        self.assertEqual(self.events[-2:], [("error", "on_device_unavailable"), ("closed", "")])
        self.spawn.assert_called_once()

    def test_stop_before_start_never_captures(self):
        self.listener.stop()
        self.listener.start()
        self.assertTrue(self.listener.closed.wait(3))
        self.assertEqual(self.events, [("closed", "")])
        self.spawn.assert_not_called()
