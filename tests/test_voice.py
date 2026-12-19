"""Offline tests only. No microphone, audible playback, model or permission request."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import voice


def packet(**data):
    return json.dumps(data).encode()


class VoiceTests(TestCase):
    def stub(self, target, **kwargs):
        p = patch(target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.spawn = self.stub("skydive.voice.subprocess.Popen")
        self.probe = self.stub("skydive.voice.subprocess.run")
        self.probe.return_value.stdout = packet(ok=True, speech=True, microphone=True, available=True)
        self.stub("skydive.voice.DICTATE", new=Mock(is_file=Mock(return_value=True)))
        self.stub("skydive.voice.SAY", new=Mock(is_file=Mock(return_value=True)))
        self.model = self.stub("skydive.voice._model", return_value=None)
        self.proc = self.spawn.return_value
        self.proc.returncode = 0
        self.proc.poll.return_value = None
        self.proc.communicate.return_value = (packet(ok=True, text="계산기를 열어 주세요"), None)

    def test_status_never_listens_and_distinguishes_local_fallback(self):
        self.probe.return_value.stdout = packet(ok=False, speech=False, microphone=True,
                                              available=True, error="speech_permission_required")
        self.assertEqual(voice.status()["error"], "speech_permission_required")
        self.model.return_value = Path("cached")
        self.assertEqual(voice.status(), dict(ok=True, fallback=True, native=False, speaker=True,
                                             microphone=True, speech=False, error=""))
        self.probe.return_value.stdout = packet(ok=False, speech=False, microphone=False, available=False)
        self.assertEqual(voice.status()["error"], "microphone_permission_required")
        for request in self.probe.call_args_list:
            self.assertEqual(request.args[0], [voice.DICTATE, "--status"])
            self.assertEqual(request.kwargs["stdin"], subprocess.DEVNULL)
        self.spawn.assert_not_called()

    def test_status_failure_never_opens_audio(self):
        self.probe.side_effect = subprocess.TimeoutExpired("probe", 5)
        with self.assertRaisesRegex(ValueError, "^voice_unavailable$"):
            voice.Recorder().listen()
        self.spawn.assert_not_called()

    def test_native_preferred_and_draft_is_returned_once(self):
        self.model.return_value = Path("cached")
        recorder = voice.Recorder()
        self.assertEqual(recorder.listen(), "계산기를 열어 주세요")
        self.assertEqual(recorder.backend, "apple")
        self.assertEqual(self.spawn.call_args.args[0], [voice.DICTATE, "--listen"])
        with self.assertRaises(ValueError):
            recorder.listen()
        self.spawn.assert_called_once()

    def test_finish_is_idempotent_and_requests_final_recognition(self):
        recorder = voice.Recorder()

        def simulate_helper(**kwargs):
            recorder.finish()
            recorder.finish()
            fd = self.spawn.call_args.kwargs["stdin"].fileno()
            os.set_blocking(fd, False)
            self.assertEqual(os.read(fd, 128), b"finish\n")
            return packet(ok=True, text="한국어\n 초안"), None

        self.proc.communicate.side_effect = simulate_helper
        self.assertEqual(recorder.listen(), "한국어 초안")
        self.proc.kill.assert_not_called()

    def test_cancel_during_capture_discards_late_reply(self):
        recorder = voice.Recorder()

        def reply(**kwargs):
            recorder.cancel()
            return packet(ok=True, text="late draft"), None

        self.proc.communicate.side_effect = reply
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            recorder.listen()
        self.proc.kill.assert_called_once()

    def test_finish_or_cancel_before_worker_start_never_records(self):
        for method, expected in [("cancel", "cancelled"), ("terminate", "cancelled"), ("finish", "no_speech")]:
            recorder = voice.Recorder()
            getattr(recorder, method)()
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, expected):
                recorder.listen()
        self.spawn.assert_not_called()

    def test_timeout_kills_and_reaps_helper(self):
        self.proc.communicate.side_effect = [subprocess.TimeoutExpired("capture", 58), (b"", None)]
        with self.assertRaisesRegex(ValueError, "^voice_timeout$"):
            voice.Recorder().listen()
        self.proc.kill.assert_called_once()
        self.assertEqual(self.proc.communicate.call_count, 2)

    def test_whisper_audio_stays_in_local_pipe(self):
        self.model.return_value = Path("cached")
        self.probe.return_value.stdout = packet(ok=False, speech=False, microphone=True, available=True)
        pcm = packet(ok=True, rate=48000, pcm="private-pcm")
        self.proc.communicate.side_effect = [(pcm, None), (packet(ok=True, text="받아쓰기"), None)]
        recorder = voice.Recorder()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "private-key"}):
            self.assertEqual(recorder.listen(), "받아쓰기")
        capture, worker = self.spawn.call_args_list
        self.assertEqual(recorder.backend, "whisper")
        self.assertEqual(capture.args[0], [voice.DICTATE, "--capture"])
        self.assertEqual(worker.args[0][-1], "--decode")
        self.assertEqual(worker.kwargs["env"]["HF_HUB_OFFLINE"], "1")
        self.assertNotIn("private-key", str(worker))
        self.assertNotIn("private-pcm", str(worker))
        self.assertEqual(self.proc.communicate.call_args.kwargs["input"], pcm)

    def test_invalid_reply_no_speech_and_denied_access_do_not_expose_raw_message(self):
        for payload, error in [(b"bad", "recognition_failed"), (packet(ok=True, text="   "), "no_speech"),
                               (packet(ok=False, error="private-diagnostic"), "recognition_failed"),
                               (packet(ok=False, error="microphone_permission_required"), "microphone_permission_required")]:
            self.proc.communicate.return_value = (payload, None)
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, f"^{error}$"):
                voice.Recorder().listen()

    def test_explicit_speech_uses_fixed_voice_and_no_argv_content(self):
        speaker = voice.Speaker()
        self.spawn.assert_not_called()
        speaker.speak("하나 [[slnc 100]] 둘")
        self.assertEqual(self.spawn.call_args.args[0], [voice.SAY, "-v", "Yuna", "-f", "-"])
        self.assertEqual(self.proc.communicate.call_args.kwargs["input"], "하나 slnc 100 둘".encode())
        with self.assertRaises(ValueError):
            speaker.speak("repeat")
        self.spawn.assert_called_once()

    def test_cancel_readback_before_start(self):
        speaker = voice.Speaker()
        speaker.cancel()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            speaker.speak("아무것도 재생하지 않습니다")
        self.spawn.assert_not_called()


class CacheTests(TestCase):
    def test_only_opted_in_stream_preloads_local_vad_and_keeps_cpu_precision(self):
        base = Path("/mock/models--Systran--faster-whisper-base/snapshots/sample")
        whisper, vad = Mock(), Mock()
        with patch.dict("sys.modules", {"faster_whisper": whisper, "faster_whisper.vad": vad}), \
                patch.object(voice, "_model", return_value=base):
            self.assertIs(voice._load_whisper(), whisper.WhisperModel.return_value)
            vad.get_vad_model.assert_not_called()
            self.assertIs(voice._load_whisper(streaming=True), whisper.WhisperModel.return_value)
            vad.get_vad_model.assert_called_once_with()
            whisper.WhisperModel.assert_called_with(str(base), local_files_only=True, device="cpu",
                                                     compute_type="int8", cpu_threads=4)
            whisper.WhisperModel.return_value.transcribe.assert_not_called()

    def test_only_complete_local_model_is_selected(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, HF_HUB_CACHE=tmp), \
                patch("skydive.voice.find_spec", return_value=object()):
            path = Path(tmp) / "models--Systran--faster-whisper-base/snapshots/sample"
            path.mkdir(parents=True)
            for name in ["model.bin", "config.json"]:
                (path / name).touch()
            self.assertIsNone(voice._model())
            (path / "tokenizer.json").touch()
            self.assertEqual(voice._model(), path)
