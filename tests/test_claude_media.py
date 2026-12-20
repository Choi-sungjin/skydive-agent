"""Offline contract tests. No login or provider call is made."""
import base64
from importlib.util import find_spec
from io import BytesIO
import json
import subprocess
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive import claude_media as media


MODEL = "claude-sonnet-5-5"
AUTH = dict(loggedIn=True, authMethod="claude.ai", apiProvider="firstParty", subscriptionType="team")


def stream(*events):
    return b"\n".join(json.dumps(e).encode() for e in events)


ASSISTANT = dict(type="assistant", message=dict(model=MODEL, content=[dict(type="text", text="ok")]))
RESULT = dict(type="result", subtype="success", result="ok", is_error=False, modelUsage={MODEL: {}})


class ClaudeMediaTests(TestCase):
    def test_response_needs_matching_assistant_and_usage_model(self):
        self.assertEqual(media._response(stream(ASSISTANT, RESULT), 0), ("ok", MODEL))
        for messages in [
            (RESULT,), (ASSISTANT,), (ASSISTANT, RESULT, RESULT),
            (ASSISTANT, dict(RESULT, modelUsage={"claude-other": {}})),
            (ASSISTANT, dict(RESULT, permission_denials=[{}])),
            (dict(ASSISTANT, message=dict(model=MODEL, content=[dict(type="tool_use")])), RESULT),
        ]:
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                media._response(stream(*messages), 0)

    def test_error_messages_do_not_echo_private_diagnostics(self):
        for data, code in [
            (b"private troubleshooting text", "unsupported_media_format"),
            (stream(dict(RESULT, is_error=True, result="private quota exceeded")), "usage_limit"),
            (stream(dict(RESULT, is_error=True, result="private auth failure")), "login_required"),
            (stream(dict(RESULT, is_error=True, result="private")), "provider_failed"),
        ]:
            with self.assertRaisesRegex(ValueError, "^" + code + "$"):
                media._response(data, 1)

    def test_subscription_guard_rejects_keys_cloud_and_invalid_profiles_before_media(self):
        with patch.object(media, "_message") as encode, patch.object(media, "_run") as run, \
                patch.object(media.drivers, "command", return_value=(["claude", "--output-format", "json"], {})):
            for status in [dict(AUTH, loggedIn=False), dict(AUTH, authMethod="api_key"),
                           dict(AUTH, apiProvider="bedrock"), dict(AUTH, subscriptionType=None), {}]:
                run.return_value = (0, stream(status))
                with self.assertRaisesRegex(ValueError, "subscription_login_required"):
                    media.ask("claude-team", "test", None, 4, Event())
            self.assertEqual(run.call_count, 5)
            encode.assert_not_called()
            with self.assertRaisesRegex(ValueError, "unknown_provider"):
                media.ask("other", "test", None, 4, Event())

    def test_cancellation_before_launch_and_timeout_kill_only_the_child_group(self):
        stop = Event()
        stop.set()
        with patch.object(media.drivers, "command") as command:
            with self.assertRaisesRegex(ValueError, "cancelled"):
                media.ask("claude-personal", "test", None, 4, stop)
            command.assert_not_called()
        with patch.object(subprocess, "Popen") as launch, patch.object(media.os, "killpg") as kill:
            child = launch.return_value.__enter__.return_value
            child.pid = 8765
            child.poll.return_value = None
            child.communicate.side_effect = subprocess.TimeoutExpired("test", .1)
            with self.assertRaisesRegex(ValueError, "provider_timeout"):
                media._run(["claude"], {}, ".", b"private", Event(), .1)
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            kill.assert_called_once_with(child.pid, media.signal.SIGKILL)
            child.wait.assert_called_once()

    def test_active_cancellation_discards_late_output_and_signals_only_our_group(self):
        stop, released = Event(), Event()

        def communicate(data, *, timeout):
            stop.set()
            self.assertTrue(released.wait(1))
            return stream(ASSISTANT, RESULT), None

        with patch.object(subprocess, "Popen") as launch, patch.object(media.os, "killpg") as kill:
            child = launch.return_value.__enter__.return_value
            child.pid = 4321
            child.poll.return_value = None
            child.communicate.side_effect = communicate
            kill.side_effect = lambda *_: released.set()
            with self.assertRaisesRegex(ValueError, "cancelled"):
                media._run(["claude"], {}, ".", b"test", stop, 10)
            child.communicate.assert_called_once()
            kill.assert_called_once_with(child.pid, media.signal.SIGKILL)

    def test_group_permission_race_falls_back_only_to_owned_live_process(self):
        for running in (False, True):
            with self.subTest(running=running), patch.object(subprocess, "Popen") as launch, \
                    patch.object(media.os, "killpg", side_effect=PermissionError) as signal_group:
                child = launch.return_value.__enter__.return_value
                child.pid = 8841
                child.poll.side_effect = [None, None if running else 0]
                child.communicate.side_effect = subprocess.TimeoutExpired("test", 1)
                with self.assertRaisesRegex(ValueError, "^provider_timeout$"):
                    media._run(["fixture"], {}, ".", b"private", Event(), 1)
                signal_group.assert_called_once_with(child.pid, media.signal.SIGKILL)
                self.assertEqual(child.kill.call_count, int(running))
                child.wait.assert_called_once_with()

    def test_watch_cancellation_with_denied_group_signal_waits_for_direct_child(self):
        stop, released = Event(), Event()

        def communicate(data, timeout):
            stop.set()
            self.assertTrue(released.wait(1))
            return stream(ASSISTANT, RESULT), None

        with patch.object(subprocess, "Popen") as launch, \
                patch.object(media.os, "killpg", side_effect=PermissionError):
            child = launch.return_value.__enter__.return_value
            child.pid = 8841
            child.poll.return_value = None
            child.kill.side_effect = released.set
            child.communicate.side_effect = communicate
            with self.assertRaisesRegex(ValueError, "^cancelled$"):
                media._run(["fixture"], {}, ".", b"private", stop, 1)
            child.kill.assert_called_once_with()
            child.communicate.assert_called_once()


@skipUnless(find_spec("numpy") and find_spec("PIL"), "Optional RGB transport dependencies not installed")
class ClaudeFrameTests(TestCase):
    def test_all_frames_in_order_in_one_request_and_no_file_or_prompt_args(self):
        import numpy as np
        from PIL import Image

        for profile in media.PROFILES:
            source = np.zeros((18, 24, 32, 3), dtype=np.uint8)
            for i, frame in enumerate(source):
                frame[:, :] = (i * 12, 22, 240 - i * 12)
            argv = ["claude", "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence",
                    "--output-format", "json"]
            env = {"CLAUDE_CONFIG_DIR": "/test/" + profile, "ANTHROPIC_API_KEY": "not-real",
                   "CLAUDE_CODE_USE_BEDROCK": "1"}
            expected = media.drivers.CATALOG[profile].model_id or MODEL
            assistant = dict(ASSISTANT, message=dict(ASSISTANT["message"], model=expected))
            result_event = dict(RESULT, modelUsage={expected: {}})
            with patch.object(media.drivers, "command", return_value=(argv, env)) as command, \
                    patch.object(media, "_run", side_effect=[(0, stream(AUTH)), (0, stream(assistant, result_event))]) as run:
                result = media.ask(profile, "private prompt", source, 6., Event())
            self.assertEqual(result, ("ok", expected))
            command.assert_called_once_with(profile)
            self.assertEqual(run.call_args_list[0].args[0], ["claude", "auth", "status", "--json"])
            args, child_env, _, data, _, _ = run.call_args.args
            self.assertEqual(child_env, {"CLAUDE_CONFIG_DIR": "/test/" + profile})
            self.assertNotIn("private prompt", str(args))
            self.assertNotIn(b"/test/", data)
            self.assertNotIn(b"not-real", data)
            self.assertEqual(args[args.index("--input-format")+1], "stream-json")
            self.assertEqual(args[args.index("--prompt-suggestions")+1], "false")
            self.assertIn("--restricted", args)
            self.assertIn("--no-session-persistence", args)
            self.assertEqual(len(data.splitlines()), 1)
            blocks = json.loads(data)["message"]["content"]
            self.assertEqual(len(blocks), len(source) + 1)
            self.assertIn("private prompt", blocks[-1]["text"])
            self.assertIn("6 fps", blocks[-1]["text"])
            for expected, block in zip(source, blocks):
                self.assertEqual(block["type"], "image")
                self.assertEqual(block["source"]["type"], "base64")
                self.assertEqual(block["source"]["media_type"], "image/jpeg")
                with Image.open(BytesIO(base64.b64decode(block["source"]["data"], validate=True))) as image:
                    np.testing.assert_allclose(np.asarray(image), expected, atol=3)

    def test_no_sparse_fallback_on_invalid_or_oversized_clip(self):
        import numpy as np

        frames = np.zeros((4, 32, 32, 3), dtype=np.uint8)
        for bad in (frames[:1], frames[..., 0], frames.astype(float), "movie.mp4"):
            with self.assertRaisesRegex(ValueError, "invalid_video_request"):
                media._message("test", bad, 4, Event())
        with patch.object(media, "MAX_BYTES", 1), self.assertRaisesRegex(ValueError, "video_too_large"):
            media._message("test", frames, 4, Event())
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with self.assertRaisesRegex(ValueError, "cancelled"):
            media._message("test", frames, 4, stop)

    def test_identical_frames_reuse_only_local_encoding_without_shortening_video(self):
        import numpy as np
        from PIL import Image

        frames = np.zeros((6, 32, 48, 3), dtype=np.uint8)
        frames[3:, :, :, 0] = 255
        with patch.object(Image, "fromarray", wraps=Image.fromarray) as encode:
            payload = media._message("test", frames, 2, Event())
        self.assertEqual(encode.call_count, 2)
        parts = json.loads(payload)["message"]["content"]
        self.assertEqual(len(parts), 7)
        self.assertEqual(parts[:3], [parts[0]] * 3)
        self.assertEqual(parts[3:6], [parts[3]] * 3)
        self.assertNotEqual(parts[2], parts[3])
