"""Synthetic local transport tests. No Ollama process, model, or network access."""
from base64 import b64decode
from io import BytesIO
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skydive import muse_media as muse

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None


TAG = "muse-glimmer-1.5:30b"
INFO = dict(details={"format": "gguf", "family": "muse-glimmer"},
            model_info={"general.architecture": "muse-glimmer"},
            capabilities=["completion", "vision", "tools", "thinking"])
SCHEMA = {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"]}


def response(content="answer"):
    return dict(model=TAG, done=True, done_reason="stop",
                message=dict(role="assistant", content=content, thinking="PRIVATE"))


class MuseTests(TestCase):
    def setUp(self):
        self.stopped = Event()
        ready = patch("skydive.muse_runtime._ready",return_value=True)
        self.addCleanup(ready.stop)
        ready.start()
        config = patch("skydive.muse_runtime.Path.home",return_value=__import__("pathlib").Path("/mock/empty"))
        self.addCleanup(config.stop)
        config.start()
        guard = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        guard.start()
        self.addCleanup(guard.stop)
        post = patch("skydive.muse_media._post", side_effect=[INFO, response()])
        self.addCleanup(post.stop)
        self.post = post.start()

    def test_text_only_turn_pins_exact_tag_and_returns_only_answer(self):
        with patch.dict("os.environ", {"SKYDIVE_OLLAMA_MODEL": "unrelated:latest"}, clear=True):
            self.assertEqual(muse.ask("question", None, 2, self.stopped), ("answer", TAG))
        preflight, chat = self.post.call_args_list
        self.assertEqual(preflight.kwargs["port"], 11434)
        self.assertEqual(chat.kwargs["port"], 11434)
        self.assertEqual(preflight.args[:2], ("/api/show", {"model": TAG}))
        self.assertEqual(chat.args[0], "/api/chat")
        payload = chat.args[1]
        self.assertEqual(payload["model"], TAG)
        self.assertEqual(payload["messages"], [{"role": "user", "content": "question"}])
        self.assertEqual(payload["think"], "low")
        self.assertFalse(payload["stream"])
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["keep_alive"],"90s")
        self.assertLessEqual(payload["options"]["num_ctx"], 8192)
        self.assertEqual(payload["options"]["draft_num_predict"], 0)
        self.assertEqual(payload["options"]["num_predict"], 1024)

    def test_action_cap_retains_document_and_open_ended_budgets(self):
        action = {"type": "object", "properties": {"action": {"enum": ["click"]}, "index": {"type": "integer"}}}
        deliver = {"type": "object", "properties": {"action": {"enum": ["deliver"]}, "text": {"type": "string"}}}
        self.assertEqual(muse._output_budget(action), 512)
        self.assertEqual(muse._output_budget({"anyOf": [action]}), 512)
        for schema in (None, "json", {"anyOf": [action, deliver]}, {"type": "object"}):
            with self.subTest(schema=schema):
                self.assertEqual(muse._output_budget(schema), 1024)

    def test_apple_silicon_local_mlx_build(self):
        self.post.side_effect=[dict(INFO,details=dict(format="safetensors",family="muse_glimmer",runner="mlx"),
                                    model_info={"general.architecture":"muse_glimmer"}),response()]
        self.assertEqual(muse.ask("test",None,2,self.stopped),("answer",TAG))

    def test_optional_isolated_runtime_never_changes_generic_ollama_target(self):
        with patch.dict("os.environ", {"SKYDIVE_MUSE_PORT": "11443", "OLLAMA_HOST": "https://invalid.test"}):
            self.assertEqual(muse.ask("question", None, 2, self.stopped), ("answer", TAG))
            self.assertEqual([c.kwargs["port"] for c in self.post.call_args_list], [11443, 11443])
            with patch("skydive.ollama_media.HTTPConnection") as connect:
                from skydive.ollama_media import _post
                connect.return_value.getresponse.return_value.status = 404
                with self.assertRaisesRegex(ValueError, "ollama_model_missing"):
                    _post("/api/show", {}, self.stopped, 1)
                connect.assert_called_once_with("127.0.0.1", 11434, timeout=3)
                connect.reset_mock()
                with self.assertRaisesRegex(ValueError, "ollama_model_missing"):
                    _post("/api/show", {}, self.stopped, 1, port=11443)
                connect.assert_called_once_with("127.0.0.1", 11443, timeout=3)

    def test_invalid_port_is_not_a_fallback_or_a_network_destination(self):
        for port in ("0", "11435", "http://localhost:11443", "11443/path", ""):
            with self.subTest(port=port), patch.dict("os.environ", {"SKYDIVE_MUSE_PORT": port}), \
                    self.assertRaisesRegex(ValueError, "^invalid_ollama_port$"):
                muse.check()
        self.post.assert_not_called()

    def test_remote_wrong_family_and_missing_vision_fail_before_user_input(self):
        for bad in [dict(INFO, remote_host="other"), dict(INFO, remote_model="hosted"),
                    dict(INFO, details={"format": "gguf", "family": "qwen3vl"}),
                    dict(INFO, model_info={"general.architecture": "llama"}),
                    dict(INFO, capabilities=["completion"]), {}]:
            self.post.side_effect = [bad]
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "model_not_confirmed|vision_model_required"):
                muse.ask("sensitive", None, 2, self.stopped)
        self.assertTrue(all(call.args[:2] == ("/api/show", {"model": TAG}) for call in self.post.call_args_list))

    def test_missing_model_never_pulls_or_retries(self):
        self.post.side_effect = ValueError("ollama_model_missing")
        with self.assertRaisesRegex(ValueError, "ollama_model_missing"):
            muse.ask("unused", None, 2, self.stopped)
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[0], "/api/show")

    def test_reply_cannot_substitute_a_different_model_or_a_tool_call(self):
        tools = response()
        tools["message"]["tool_calls"] = [{"name": "open"}]
        for result in [dict(response(), model="muse-glimmer:30b"), dict(response(), done=False),
                       dict(response(), done_reason="length"), tools, response(""), response("x" * 6001)]:
            self.post.side_effect = [INFO, result]
            with self.subTest(result=result.get("model")), self.assertRaises(ValueError):
                muse.ask("request", None, 2, self.stopped)

    def test_invalid_json_never_falls_back_to_free_text(self):
        for text in ["[]", "plain text", '{"action":"one","action":"two"}']:
            self.post.side_effect = [INFO, response(text)]
            with self.assertRaisesRegex(ValueError, "invalid_json"):
                muse.ask("request", None, 2, self.stopped, schema=SCHEMA)

    def test_cancelled_before_or_during_preflight_never_dispatches_chat(self):
        self.stopped.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            muse.ask("request", None, 2, self.stopped)
        self.post.assert_not_called()
        self.stopped.clear()
        self.post.side_effect = lambda *_, **kwargs: self.stopped.set() or INFO
        with self.assertRaisesRegex(ValueError, "cancelled"):
            muse.ask("request", None, 2, self.stopped)
        self.post.assert_called_once()

    @skipUnless(np is not None, "NumPy and Pillow required for RGB tests")
    def test_ordered_frame_sequence_with_optional_schema(self):
        frames = np.stack([np.full((32, 32, 3), i, dtype=np.uint8) for i in (40, 90, 25, 218)])
        text = '{"action":"finish"}'
        self.post.side_effect = [INFO, response(text)]
        self.assertEqual(muse.ask("describe", frames, 6, self.stopped, schema=SCHEMA), (text, TAG))
        payload = self.post.call_args.args[1]
        self.assertEqual(payload["format"], SCHEMA)
        message, = payload["messages"]
        self.assertIn("6 fps", message["content"])
        values = [Image.open(BytesIO(b64decode(s))).getpixel((0, 0))[0] for s in message["images"]]
        self.assertEqual(values, [40, 90, 25, 218])

    @skipUnless(np is not None, "NumPy and Pillow required for RGB tests")
    def test_native_clip_keeps_every_frame_on_the_same_short_context(self):
        for count in (2, 6):
            values = np.arange(count, dtype=np.uint8) * 40
            source = np.broadcast_to(values[:, None, None, None], (count, 480, 768, 3))
            self.post.side_effect = [INFO, response('{"action":"finish"}')]
            muse.ask("x" * 3500, source, 6, self.stopped, schema=SCHEMA)
            payload = self.post.call_args.args[1]
            self.assertEqual(payload["think"], "low")
            self.assertIs(payload["format"], SCHEMA)
            self.assertEqual(payload["options"]["num_predict"], 512)
            self.assertEqual(payload["options"]["num_ctx"], 8192)
            self.assertEqual(payload["options"]["draft_num_predict"], 0)
            images = payload["messages"][0]["images"]
            self.assertEqual(len(images), count)
            for expected, encoded in zip(values, images):
                with Image.open(BytesIO(b64decode(encoded))) as image:
                    self.assertEqual(image.size, (512, 320))
                    self.assertEqual(image.getpixel((0, 0)), (expected,) * 3)

    def test_truncated_decision_never_reaches_caller_or_triggers_a_retry(self):
        self.post.side_effect = [INFO, dict(response('{"action":"click"}'), done_reason="length")]
        with self.assertRaisesRegex(ValueError, "ollama_incomplete"):
            muse.ask("one step", None, 2, self.stopped, schema=SCHEMA)
        self.assertEqual(self.post.call_count, 2)

    @skipUnless(np is not None, "NumPy and Pillow required for RGB tests")
    def test_single_still_image_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid_video"):
            muse.ask("request", np.zeros((1, 32, 32, 3), dtype=np.uint8), 6, self.stopped)
        self.post.assert_called_once()
