"""Synthetic ordered video only. The local end-to-end test is opt-in."""
from base64 import b64decode
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import socket
from threading import Event
from unittest import skipUnless, TestCase
from unittest.mock import Mock, patch

from skydive import ollama_media as media

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    np = None

INFO = {"details": {"family": "qwen3vl", "format": "gguf"}, "capabilities": ["vision", "completion"]}
SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["finish", "blocked"]}, "summary": {"type": "string"}},
    "required": ["action", "summary"], "additionalProperties": False}


def answer(content="response"):
    return {"model": media.MODEL, "done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": content}}


@skipUnless(np is not None, "optional local video dependencies required")
class OllamaVideoTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.clip = np.stack([np.full((64, 96, 3), v, dtype=np.uint8) for v in [30, 170, 70, 210]])
        stub = patch("skydive.ollama_media._post", side_effect=[INFO, answer()])
        self.addCleanup(stub.stop)
        self.post = stub.start()

    def test_every_frame_in_sequence_in_one_turn(self):
        text, model = media.ask(media.MODEL, "which order?", self.clip[::-1], 2, self.stop)
        self.assertEqual((text, model), ("response", "qwen3-vl:2b-instruct"))
        probe, chat = self.post.call_args_list
        self.assertEqual(probe.args[:2], ("/api/show", {"model": media.MODEL}))
        self.assertEqual(chat.args[0], "/api/chat")
        body = chat.args[1]
        self.assertEqual(body["model"], model)
        self.assertFalse(body["stream"])
        self.assertLessEqual(body["options"]["num_predict"], 1024)
        message, = body["messages"]
        self.assertIn("2 fps", message["content"])
        self.assertTrue(message["content"].endswith("which order?"))
        decoded = [Image.open(BytesIO(b64decode(encoded))).getpixel((0, 0))[0]
                   for encoded in message["images"]]
        self.assertEqual(decoded, [210, 70, 170, 30])

    def test_schema_and_initial_turn(self):
        self.post.side_effect = [INFO, answer('{"action":"finish","summary":"done"}')]
        media.ask(media.MODEL, "Choose an action.", None, 2, self.stop, schema=SCHEMA)
        payload = self.post.call_args.args[1]
        self.assertEqual(payload["format"], SCHEMA)
        self.assertNotIn("images", payload["messages"][0])

    def test_declines_text_only_and_remote_models_without_sending_content(self):
        for name in ["qwen2.5:1.5b", "qwen3-vl:2b", "qwen3-vl:235b-cloud", "other/model", ""]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "vision_model_required"):
                media.ask(name, "private", self.clip, 2, self.stop)
        self.post.assert_not_called()
        for info in [dict(INFO, capabilities=["completion"]), dict(INFO, remote_model="remote"),
                     dict(INFO, remote_host="example.invalid"), dict(INFO, details={"format": "remote"})]:
            self.post.side_effect = [info]
            with self.assertRaisesRegex(ValueError, "vision_model_required"):
                media.ask(media.MODEL, "private", self.clip, 2, self.stop)
        self.assertNotIn("private", str(self.post.call_args_list))

    def test_rejects_single_images_wrong_channels_wrong_type_and_nonfinite_fps(self):
        self.post.side_effect = None
        self.post.return_value = INFO
        for frames, rate in [(self.clip[0], 2), (self.clip[:1], 2), (self.clip[:, :, :, :1], 2),
                             (self.clip.astype(float), 2), (self.clip, float("nan")), (self.clip, True)]:
            with self.assertRaisesRegex(ValueError, "^invalid_video$"):
                media.ask(media.MODEL, "question", frames, rate, self.stop)
        self.assertTrue(all(c.args[0] == "/api/show" for c in self.post.call_args_list))

    def test_model_mismatch_truncation_tools_and_invalid_schema_replies(self):
        for result in [dict(answer(), model="other"), dict(answer(), done=False),
                       dict(answer(), done_reason="length"), answer(""), answer("x" * 6001),
                       answer('{"action":"blocked","action":"finish"}'),
                       dict(answer(), message=dict(role="assistant", content="{}", tool_calls=[{}]))]:
            self.post.side_effect = [INFO, result]
            with self.assertRaises(ValueError):
                media.ask(media.MODEL, "question", self.clip, 2, self.stop, schema=SCHEMA)

    def test_cancelled_does_not_dispatch(self):
        self.stop.set()
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            media.ask(media.MODEL, "question", self.clip, 2, self.stop)
        self.post.assert_not_called()


class LocalTransportTests(TestCase):
    def test_loopback_only_no_redirects_or_proxy(self):
        with patch("skydive.ollama_media.HTTPConnection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaisesRegex(ValueError, "request_failed"):
                media.check()
            connect.assert_called_once_with("127.0.0.1", 11434, timeout=3)
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_stop_interrupts_blocking_read_and_discards_body(self):
        stopped, interrupted = Event(), Event()
        conn = Mock()
        conn.sock.shutdown.side_effect = lambda mode: interrupted.set()

        def block():
            stopped.set()
            self.assertTrue(interrupted.wait(2))
            raise OSError()

        conn.getresponse.side_effect = block
        with patch("skydive.ollama_media.HTTPConnection", return_value=conn):
            with self.assertRaisesRegex(ValueError, "^cancelled$"):
                media.check(stopped=stopped)
        conn.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        conn.close.assert_called_once()


@skipUnless(np is not None and os.getenv("SKYDIVE_TEST_OLLAMA_VIDEO") == "1",
            "opt in to a synthetic, local Qwen3-VL run")
class LocalBlindVideoTests(TestCase):
    def test_moving_digits_forward_and_backward(self):
        font = next((Path(p) for p in ["/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if Path(p).is_file()), None)
        if not font:
            self.skipTest("Requires a local bold font")
        face = ImageFont.truetype(str(font), 192)
        expected = secrets.SystemRandom().sample(range(110, 990), 3)
        video = []
        for t in range(6):
            frame = Image.new("RGB", (768, 480), "#142439")
            x = int(768 * (.25 + .5 * t / 5))
            ImageDraw.Draw(frame).text((x, 240), str(expected[t // 2]), font=face, fill="white", anchor="mm")
            video.append(np.asarray(frame))
        frames = np.stack(video)
        schema = {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["finish", "blocked"]},
            "summary": {"type": "string", "pattern": "^[0-9]{3},[0-9]{3},[0-9]{3}$"}},
            "required": ["action", "summary"], "additionalProperties": False}
        prompt = ("This 3-second clip shows a moving number. Read each second's digits in sequence: "
                  "first, middle, last. Identical adjacent readings belong to one second. Return action "
                  "finish with your best reading formatted as ddd,ddd,ddd in summary. No spaces or explanation.")
        for clip, values in [(frames, expected), (frames[::-1], expected[::-1])]:
            text, model = media.ask(media.MODEL, prompt, clip, 2, Event(), schema=schema)
            self.assertEqual(model, media.MODEL)
            result = json.loads(text)
            self.assertEqual(result["action"], "finish")
            self.assertEqual(result["summary"].replace(" ", "").split(","), list(map(str, values)))
