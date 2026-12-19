"""Synthetic RGB frames and an offline Grok CLI stand-in. No provider calls."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skydive import grok_media

try:
    import numpy as np
    from PIL import Image  # noqa: F401
except ImportError:
    np = None


def result(**changes):
    data = dict(type="result", stopReason="end_turn", text="  reply  ",
                modelUsage={"grok-4.6": {"modelCalls": 1}})
    return json.dumps(dict(data, **changes)).encode()


class ResponseTests(TestCase):
    def test_requires_confirmed_model_and_completed_reply(self):
        self.assertEqual(grok_media._reply(result()), ("reply", "grok-4.6"))
        for bad in (b"plain output", b"[]", result(is_error=True), result(text=""),
                    result(stopReason="max_tokens"), result(modelUsage=None),
                    result(modelUsage={"other": {}}), result(modelUsage={}),
                    result(modelUsage={"grok-4.6": {}, "other": {}})):
            with self.assertRaises(ValueError):
                grok_media._reply(bad)

    def test_pre_cancelled_never_starts_cli(self):
        stop = Event()
        stop.set()
        with patch("skydive.grok_media.command") as command:
            with self.assertRaisesRegex(ValueError, "^cancelled$"):
                grok_media.ask("test", None, 2, stop)
            command.assert_not_called()


# Run only this Python code as a sibling subprocess to exercise FIFO framing and
# the actual command-line flags. It has no access to provider authentication.
STAND_IN = """
from io import BytesIO
import base64, json, os, stat, sys
from pathlib import Path
from PIL import Image  # noqa: F401
args = sys.argv[1:]
assert args[args.index("--tools")+1] == ""
assert all(arg in args for arg in ["--no-subagents","--no-memory","--disable-web-search"])
assert args[args.index("--model")+1] == "grok-4.6"
assert "-p" not in args and "--prompt-json" not in args
assert "private-phrase" not in " ".join(args) and "XAI_API_KEY" not in os.environ
path = Path(args[args.index("--prompt-file")+1])
assert path.parent.samefile(".") and path.suffix == ".json"
info = path.lstat()
assert stat.S_ISFIFO(info.st_mode) and info.st_mode & 0o077 == 0
with path.open("rb") as source:
    blocks = json.load(source)
assert len(blocks) == 7
assert "private-phrase" in blocks[0]["text"] and "2 fps" in blocks[0]["text"]
assert "@file" not in blocks[0]["text"]
for i, block in enumerate(blocks[1:]):
    assert block["type"] == "image" and block["mimeType"] == "image/jpeg"
    frame = Image.open(BytesIO(base64.b64decode(block["data"], validate=True)))
    assert frame.size == (768, 480) and frame.mode == "RGB"
    assert abs(frame.getpixel((0, 0))[0] - 40*i) <= 4
print(json.dumps(dict(type="result", text="ok", stopReason="end_turn",
                      modelUsage={"grok-4.6": {"modelCalls":1}})))
"""


@skipUnless(np is not None, "install numpy and Pillow for RGB transport tests")
class FrameTests(TestCase):
    def test_six_hd_frames_over_private_pipe(self):
        frames = np.random.default_rng(17).integers(0, 256, size=(6, 480, 768, 3), dtype=np.uint8)
        for i, frame in enumerate(frames):
            frame[:32, :32, :] = i * 40
        with TemporaryDirectory() as parent:
            args, _ = grok_media.command("grok")
            child = [sys.executable, "-I", "-c", STAND_IN, *args[1:]]
            with patch("skydive.grok_media.command", return_value=(child, {"HOME": parent})), \
                    patch("skydive.grok_media.TemporaryDirectory",
                          side_effect=lambda: TemporaryDirectory(dir=parent)):
                answer = grok_media.ask("private-phrase @file", frames, 2, Event())
            self.assertEqual(answer, ("ok", "grok-4.6"))
            self.assertFalse(any(Path(parent).glob("*/frames.json")))

    def test_bad_inputs_cannot_reach_cli(self):
        valid = np.zeros((3, 8, 8, 3), dtype=np.uint8)
        for frames, fps in ((valid[:1], 2), (valid, 0), (valid, True), (valid, float("nan")),
                            (valid[:, :, :, :2], 2), (valid.astype(float), 2), (None, 2)):
            with patch("skydive.grok_media.subprocess.Popen") as start:
                with self.assertRaisesRegex(ValueError, "^invalid_frames$"):
                    grok_media.ask("test", frames, fps, Event())
                start.assert_not_called()

    def test_provider_failure_never_retries_or_leaks_output(self):
        argv = [sys.executable, "-I", "-c",
                "import sys; print('quota exceeded: private-details',file=sys.stderr); sys.exit(1)", "-p"]
        with patch("skydive.grok_media.command", return_value=(argv, {})) as command:
            with self.assertRaisesRegex(ValueError, "^usage_limit$"):
                grok_media.ask("test", np.zeros((2, 16, 16, 3), np.uint8), 2, Event())
            command.assert_called_once_with("grok")
