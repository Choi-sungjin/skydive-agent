"""Offline transport tests. No screen, user profile, provider or network access."""
import base64
from io import StringIO
import json
from pathlib import Path
import subprocess
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import direct
from skydive.acp import HELIUM, Session
from skydive.video import WindowVideo


HD = dict(ok=True, permission=True, width=1024, height=640, fps=6, format="BGRA")
# Synthetic box markers for envelope tests. The codec test below uses real H.264.
PACKET = b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x01\x00\x00\x00\x0cmdat\x01\x00\xfe\xff"


class AttachmentTests(TestCase):
    def connect(self, embedded=True, model=HELIUM):
        caps = {} if embedded is None else {"embeddedContext": embedded}
        frames = [
            {"id": 1, "result": {"agentCapabilities": {"promptCapabilities": caps}}},
            {"id": 2, "result": {"sessionId": "demo", "models": {
                "availableModels": [{"modelId": HELIUM}]}}},
            {"id": 3, "result": {}},
            {"id": 4, "result": {"configOptions": [
                {"id": "model", "currentValue": "gemini-helium"},
                {"id": "thought_level", "currentValue": "xhigh"}]}},
        ]
        for num in (5, 6):
            frames.extend([
                {"method": "session/update", "params": {"sessionId": "demo", "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}},
                {"id": num, "result": {"stopReason": "end_turn"}},
            ])
        with patch("skydive.acp.subprocess.Popen") as spawn:
            child = spawn.return_value
            self.wire = StringIO()
            child.stdin.write.side_effect = self.wire.write
            child.stdout = StringIO("".join(json.dumps(dict(m, jsonrpc="2.0")) + "\n" for m in frames))
            client = Session("test-profile", "test-directory", model=model)
            self.addCleanup(client.close)
            return client

    def prompts(self):
        messages = (json.loads(line) for line in self.wire.getvalue().splitlines())
        return [m["params"]["prompt"] for m in messages if m["method"] == "session/prompt"]

    def test_mp4_bytes_round_trip_and_unique_in_memory_resources(self):
        client = self.connect()
        for n, payload in enumerate((PACKET, PACKET[:-1] + b"x"), 1):
            self.assertEqual(client.ask("watch", video=payload), "ok")
            prompts = self.prompts()
            self.assertEqual(len(prompts), n)
            text, attachment = prompts[-1]
            self.assertEqual(text, {"type": "text", "text": "watch"})
            self.assertEqual(attachment["type"], "resource")
            resource = attachment["resource"]
            self.assertEqual(resource["uri"], f"memory:///window-{n}.mp4")
            self.assertEqual(resource["mimeType"], "video/mp4")
            self.assertEqual(base64.b64decode(resource["blob"], validate=True), payload)

    def test_no_text_only_fallback_without_embedded_context_or_explicit_helium(self):
        for embedded, model in ((False, HELIUM), (1, HELIUM), (None, HELIUM), (True, None)):
            with self.subTest(embedded=embedded, model=model):
                client = self.connect(embedded, model)
                with self.assertRaisesRegex(ValueError, "^video_transport_unavailable$"):
                    client.ask("watch", video=PACKET)
                self.assertEqual(self.prompts(), [])
                self.assertEqual(client.turns, 0)

    def test_changed_model_or_thought_level_blocks_attachment(self):
        for key, value in (("model", "other"), ("thought_level", "low")):
            client = self.connect()
            client.settings[key] = value
            with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
                client.ask("watch", video=PACKET)
            self.assertEqual(self.prompts(), [])

    def test_malformed_clips_are_never_sent(self):
        client = self.connect()
        for bad in (b"", bytearray(PACKET), PACKET.replace(b"ftyp", b"bad!"),
                    PACKET[:16], PACKET + bytes(2_000_000)):
            with self.assertRaisesRegex(ValueError, "^invalid_video$"):
                client.ask("watch", video=bad)
        self.assertEqual(self.prompts(), [])


class DirectVideoTests(TestCase):
    def test_ready_requires_encoder_permission_and_hd_stream(self):
        with patch("skydive.direct.encoder", side_effect=RuntimeError("ffmpeg_required")), \
                patch("skydive.direct.availability") as probe:
            self.assertEqual(direct.ready(), "ffmpeg_required")
            probe.assert_not_called()
        with patch("skydive.direct.encoder", return_value="ffmpeg"), \
                patch("skydive.direct.availability") as probe:
            probe.side_effect = [dict(HD, permission=False), dict(HD, fps=4), dict(HD, format="RGB"), HD]
            self.assertEqual(direct.ready(), "screen_recording_permission_required")
            self.assertEqual(direct.ready(), "build_native_first")
            self.assertEqual(direct.ready(), "build_native_first")
            self.assertIsNone(direct.ready())
            self.assertEqual(probe.call_args_list, [call(hd=True)] * 4)

    def test_hd_capture_rejects_wrong_format_before_spawn(self):
        stream = WindowVideo("browser", browser_pid=42, hd=True)
        self.assertEqual((stream.width, stream.height, stream.fps, stream.frames), (1024, 640, 6, 18))
        self.assertEqual(stream.size, 1024 * 640 * 4)
        with patch("skydive.video.availability", return_value=dict(HD, format="RGB")), \
                patch("skydive.video.subprocess.Popen") as start:
            with self.assertRaisesRegex(RuntimeError, "^stream_format_changed$"):
                stream.start(Event())
            start.assert_not_called()

    def test_hd_rolling_buffer_keeps_latest_ordered_bytes(self):
        stream = WindowVideo("browser", browser_pid=42, hd=True)
        # Represent each simulated frame with its sequence number, avoiding desktop access.
        for i in range(1, 25):
            stream.samples.append(bytes([i]))
            stream.count += 1
        self.assertEqual(stream.clip(15, Event()), (bytes(range(7, 25)), 24))
        stream.close()
        self.assertFalse(stream.samples)

    def test_reuse_then_change_target_and_close(self):
        first, second = self.stream(), self.stream()
        stopped = Event()
        video = direct.DirectVideo(stopped)
        with patch("skydive.direct.WindowVideo", side_effect=[first, second]) as source, \
                patch("skydive.direct.encode", return_value=PACKET) as encode:
            self.assertEqual(video.read("browser", pid=42), PACKET)
            video.read("browser", pid=42, fresh=True)
            self.assertEqual(first.clip.call_args_list, [call(18, stopped), call(27, stopped)])
            video.read("editor", document="Skydive-aabbccdd.txt")
            first.close.assert_called_once()
            self.assertEqual(source.call_args_list, [
                call("browser", browser_pid=42, document=None, hd=True, window=None),
                call("editor", browser_pid=None, document="Skydive-aabbccdd.txt", hd=True, window=None)])
            encode.assert_called_with(b"pixels", 1024, 640, 6)
        self.assertEqual((video.clips, video.frames), (3, 54))
        self.assertEqual(video.metadata, dict(app="editor", first_frame=19, last_frame=36, frames=18,
                                              width=1024, height=640, fps=6, bytes=len(PACKET),
                                              mime="video/mp4"))
        video.close()
        second.close.assert_called_once()
        self.assertIsNone(video.metadata)

    @staticmethod
    def stream():
        stream = Mock(width=1024, height=640, fps=6, frames=18, count=18, done=Event())
        stream.clip.return_value = (b"pixels", 36)
        return stream

    def test_stop_or_lost_window_discards_the_clip(self):
        for when in ("before", "capture", "encoding"):
            with self.subTest(when=when):
                stopped = Event()
                stream = self.stream()
                video = direct.DirectVideo(stopped)
                with patch("skydive.direct.WindowVideo", return_value=stream) as start, \
                        patch("skydive.direct.encode") as encode:
                    if when == "before":
                        stopped.set()
                    elif when == "capture":
                        stream.clip.side_effect = lambda *_: (stream.done.set(), 36)
                    else:
                        encode.side_effect = lambda *_: stopped.set() or PACKET
                    with self.assertRaisesRegex(RuntimeError, "cancelled|stream_stopped"):
                        video.read("browser", pid=42)
                    if when == "before":
                        start.assert_not_called()
                    if when != "encoding":
                        encode.assert_not_called()
                    self.assertIsNone(video.metadata)
                    self.assertEqual(video.clips, 0)
                    video.close()

    def test_encoder_rejects_incomplete_input_corrupt_output_and_timeout(self):
        with patch("skydive.direct.encoder", return_value="ffmpeg"), \
                patch("skydive.direct.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "^incomplete_video$"):
                direct.encode(b"one frame", 4, 4, 6)
            run.assert_not_called()
            data = bytes(4 * 4 * 4 * 18)
            for malformed in (b"", PACKET[:16], PACKET + bytes(2_000_000)):
                run.return_value.stdout = malformed
                with self.assertRaisesRegex(RuntimeError, "^invalid_video$"):
                    direct.encode(data, 4, 4, 6)
            run.side_effect = subprocess.TimeoutExpired("ffmpeg", 8)
            with self.assertRaisesRegex(RuntimeError, "^video_encode_failed$"):
                direct.encode(data, 4, 4, 6)

    def test_local_codec_round_trip_with_synthetic_frames(self):
        try:
            ffmpeg = direct.encoder()
        except RuntimeError:
            self.skipTest("ffmpeg unavailable")
        pixels = b"".join(bytes([i * 12] * 3 + [255]) * (1024 * 640) for i in range(18))
        data = direct.encode(pixels, 1024, 640, 6)
        self.assertIn(b"moof", data)
        self.assertIn(b"avc1", data)
        decoded = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", "pipe:0", "-an",
                                  "-vf", "format=gray,crop=1:1:50:50", "-f", "rawvideo", "pipe:1"],
                                 input=data, capture_output=True, timeout=10, check=True)
        levels = decoded.stdout
        self.assertEqual(len(levels), 18)
        for i, level in enumerate(levels):
            self.assertAlmostEqual(level, i * 12, delta=3)
        probe = Path(ffmpeg).with_name("ffprobe")
        if probe.is_file():
            info = subprocess.run([probe, "-v", "error", "-show_streams", "-of", "json", "pipe:0"],
                                  input=data, capture_output=True, timeout=10, check=True)
            stream, = json.loads(info.stdout)["streams"]
            self.assertEqual(stream["codec_name"], "h264")
            self.assertEqual((stream["width"], stream["height"], stream["r_frame_rate"]), (1024, 640, "6/1"))
