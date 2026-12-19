"""Synthetic RGB and JSONL only. No account, desktop, server process or network."""
import base64
import io
import json
from pathlib import Path
import signal
import subprocess
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, call, patch

from skydive import codex_media as media, frame_media
from skydive.live import LiveRun
from skydive.live_scope import live_goal

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None


MODEL = "gpt-test"
THREAD = dict(thread=dict(id="thread", ephemeral=True), sandbox=dict(type="readOnly", networkAccess=False),
              modelProvider="openai", model=MODEL, approvalPolicy="never")
INIT = {"id": 1, "result": {}}
ACCOUNT = {"id": 2, "result": {"account": {"type": "chatgpt"}}}
START = {"id": 3, "result": THREAD}
TURN = {"id": 4, "result": {"turn": {"id": "turn", "items": []}}}
READY = [INIT, ACCOUNT, START, TURN]


def item(kind="agentMessage", *, method="item/completed", tid="thread", turn="turn", **extra):
    return dict(method=method, params=dict(threadId=tid, turnId=turn, item=dict(type=kind, **extra)))


FINAL = item(phase="final_answer", text="  approved result  ")
DONE = dict(method="turn/completed", params=dict(threadId="thread", turn=dict(
    id="turn", status="completed", items=[], error=None)))


class RoutingTests(TestCase):
    def test_frame_mode_must_be_explicit_and_profile_compatible(self):
        self.assertTrue(frame_media.validate("codex", True))
        self.assertFalse(frame_media.validate("codex", False))
        for name, raw in (("codex", 1), ("codex", "yes"), ("unregistered", True),
                          ("gemini-first", True), ("ollama-vl", False)):
            with self.assertRaisesRegex(ValueError, "unsupported_frame_profile"):
                frame_media.validate(name, raw)
        scope = live_goal({"goal": "test", "planner": "codex", "frames": True})
        self.assertIn(frame_media.notice("codex"), scope.describe())
        self.assertEqual(live_goal(scope.wire()), scope)

    def test_preflight_is_local_and_requires_the_exact_sequence_format(self):
        info = dict(ok=True, permission=True, width=768, height=480, fps=2, format="BGRA")
        with patch("skydive.video.availability") as check:
            self.assertEqual(frame_media.ready("unknown"), "unsupported_frame_profile")
            check.assert_not_called()
            check.side_effect = [dict(info, permission=False), dict(info, width=1024), dict(info, fps=6),
                                 dict(info, format="RGB"), info]
            self.assertEqual(frame_media.ready("codex"), "screen_recording_permission_required")
            for _ in range(3):
                self.assertEqual(frame_media.ready("codex"), "build_native_first")
            self.assertEqual(frame_media.ready("codex"), None if np is not None else "frame_dependencies_required")
            check.assert_called_with(sequence=True)

    def test_no_provider_or_credential_lookup_on_cancellation(self):
        stopped = Event()
        stopped.set()
        with patch.object(media, "command") as cmd, patch("skydive.drivers.run_cli") as fallback:
            with self.assertRaisesRegex(ValueError, "cancelled"):
                media.ask("prompt", None, 2, stopped)
            with self.assertRaisesRegex(ValueError, "cancelled"):
                frame_media.ask("codex", "prompt", None, stopped)
            cmd.assert_not_called()
            fallback.assert_not_called()


@skipUnless(np is not None, "install numpy and Pillow for frame tests")
class CodexMediaTests(TestCase):
    def stub(self, target, **kwargs):
        replacement = patch(target, **kwargs)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def setUp(self):
        self.stopped = Event()
        self.clip = np.zeros((6, 24, 40, 3), dtype=np.uint8)
        for i, frame in enumerate(self.clip):
            frame[:, :] = [i * 38, 42, 215 - i * 35]
        self.spawn = self.stub("skydive.codex_media.subprocess.Popen")
        self.child = self.spawn.return_value
        self.child.pid = 12345
        self.child.poll.return_value = None
        self.kill = self.stub("skydive.codex_media.os.killpg")
        self.cmd = self.stub("skydive.codex_media.command", side_effect=lambda _: ([], {
            "OPENAI_API_KEY": "test", "CODEX_API_KEY": "test", "OPENAI_BASE_URL": "test"}))
        self.stub("skydive.drivers.run_cli", side_effect=AssertionError("no text fallback"))

    def run_script(self, events):
        self.wire = io.BytesIO()
        self.child.stdin.write.side_effect = self.wire.write
        self.child.stdout = io.BytesIO(b"".join(
            (event if isinstance(event, bytes) else json.dumps(event).encode()) + b"\n"
            for event in events))
        return frame_media.ask("codex", "private prompt", self.clip, self.stopped, fps=2)

    def sent(self):
        return [json.loads(line) for line in self.wire.getvalue().splitlines()]

    def run_feed(self, feed, respond, *, initial=READY):
        """Use real queue, timeout and upload code with a synthetic JSON-RPC peer."""
        self.wire = io.BytesIO()
        self.child.stdin.write.side_effect = self.wire.write
        self.child.stdout = io.BytesIO()
        original = media._Server._send

        def begin(server):
            self.server = server
            for message in initial:
                server.events.put(message)

        def send(server, **packet):
            original(server, **packet)
            if packet.get("method") == "turn/steer":
                for message in respond(packet):
                    server.events.put(message)

        with patch.object(media._Server, "_read", begin), patch.object(media._Server, "_send", send), \
                patch.object(media, "_STEER_INTERVAL", .002):
            return media.ask("original instruction", self.clip, 2, self.stopped, feed=feed)

    def test_steer_uses_only_the_latest_clip_and_exact_turn(self):
        latest = self.clip[::-1].copy()
        feed = Mock(side_effect=[None, (latest, 6)])

        def reply(packet):
            return [item(phase="commentary", text="working"),
                    dict(id=packet["id"], result=dict(turnId="turn")), FINAL, DONE]

        self.assertEqual(self.run_feed(feed, reply), ("approved result", MODEL))
        self.assertEqual(media.steer_count(), 1)
        self.assertEqual(feed.call_count, 2)
        steering, = [row for row in self.sent() if row.get("method") == "turn/steer"]
        self.assertEqual(steering["id"], 5)
        params = steering["params"]
        self.assertEqual(set(params), {"threadId", "expectedTurnId", "input"})
        self.assertEqual((params["threadId"], params["expectedTurnId"]), ("thread", "turn"))
        label, *images = params["input"]
        self.assertIn("6 fps", label["text"])
        self.assertNotIn("original instruction", label["text"])
        self.assertEqual(len(images), len(latest))
        for expected, block in zip(latest, images):
            with Image.open(io.BytesIO(base64.b64decode(block["url"].split(",")[1]))) as image:
                np.testing.assert_allclose(np.asarray(image), expected, atol=4)
        self.assertEqual(self.run_script([*READY, FINAL, DONE]), ("approved result", MODEL))
        self.assertEqual(media.steer_count(), 0)

    def test_steering_is_bounded_and_never_uploads_after_final_or_interrupt(self):
        def reply(packet):
            ack = dict(id=packet["id"], result=dict(turnId="turn"))
            return [ack, FINAL, DONE] if packet["id"] == 8 else [ack]

        feed = Mock(return_value=(self.clip, 2))
        self.assertEqual(self.run_feed(feed, reply), ("approved result", MODEL))
        self.assertEqual((media.steer_count(), feed.call_count), (4, 4))
        feed.reset_mock()
        self.assertEqual(self.run_feed(feed, reply, initial=[*READY, FINAL, DONE]), ("approved result", MODEL))
        feed.assert_not_called()
        self.assertEqual(media.steer_count(), 0)

        def interrupted():
            self.stopped.set()
            return self.clip, 6

        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            self.run_feed(interrupted, reply)
        self.assertNotIn("turn/steer", str(self.sent()))

    def test_unconfirmed_steering_failure_and_tool_race_never_return_a_result(self):
        for event, error in (
            (dict(id=5, error={"message":"private"}), "codex_steer_failed"),
            (dict(id=5, result={"turnId":"wrong"}), "codex_steer_failed"),
            (dict(id=44, result={"turnId":"turn"}), "codex_steer_failed"),
            (DONE, "codex_steer_failed"),
            (item("commandExecution"), "unexpected_provider_tool"),
            (dict(method="model/rerouted",params=dict(threadId="thread")), "model_not_confirmed"),
            (dict(method="account/updated",params=dict(authMode="apiKey")), "subscription_login_required"),
        ):
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "^" + error + "$"):
                self.run_feed(lambda: (self.clip, 6), lambda _: [event, FINAL, DONE])
            self.assertEqual(media.steer_count(), 0)

    def test_malformed_feed_is_not_a_stealth_text_turn(self):
        for sample in ("text", (self.clip,), (self.clip[:1], 6), (self.clip, 0), (self.clip, True)):
            with self.assertRaisesRegex(ValueError, "^invalid_frames$"):
                self.run_feed(lambda: sample, lambda _: [FINAL, DONE])
            self.assertNotIn("turn/steer", str(self.sent()))

    def test_ordered_blocks_in_single_ephemeral_turn_with_verified_identity(self):
        other = [item(phase="final_answer", text="different", tid="other"),
                 item(phase="final_answer", text="irrelevant", turn="previous")]
        self.assertEqual(self.run_script([*READY, FINAL, *other, DONE]), ("approved result", MODEL))
        self.cmd.assert_called_once_with("codex")
        argv = self.spawn.call_args.args[0]
        opts = self.spawn.call_args.kwargs
        self.assertEqual(argv[:4], ["codex", "app-server", "--listen", "stdio://"])
        self.assertIn("features.shell_tool=false", argv)
        self.assertIn("mcp_servers={}", argv)
        self.assertNotIn("private prompt", str(argv))
        self.assertEqual(opts["env"], {})
        self.assertTrue(opts["start_new_session"])
        self.assertFalse(Path(opts["cwd"]).exists())
        packets = self.sent()
        self.assertEqual([r["method"] for r in packets],
                         ["initialize", "initialized", "account/read", "thread/start", "turn/start"])
        self.assertNotIn("private prompt", str(packets[:-1]))
        self.assertFalse(packets[2]["params"]["refreshToken"])
        thread = packets[3]["params"]
        self.assertEqual(thread["sandbox"], "read-only")
        self.assertTrue(thread["ephemeral"])
        self.assertFalse(thread["allowProviderModelFallback"])
        self.assertEqual(thread["dynamicTools"], [])
        turn = packets[-1]["params"]
        self.assertEqual((turn["threadId"], turn["model"]), ("thread", MODEL))
        text, *images = turn["input"]
        self.assertIn("private prompt", text["text"])
        self.assertIn("2 fps", text["text"])
        self.assertEqual(len(images), 6)
        for expected, part in zip(self.clip, images):
            self.assertEqual(part["type"], "image")
            header, payload = part["url"].split(",", 1)
            self.assertEqual(header, "data:image/jpeg;base64")
            with Image.open(io.BytesIO(base64.b64decode(payload, validate=True))) as decoded:
                np.testing.assert_allclose(np.asarray(decoded), expected, atol=4)
        self.kill.assert_called_once_with(self.child.pid, signal.SIGTERM)
        self.child.stdin.close.assert_called_once()
        self.assertTrue(self.child.stdout.closed)

    def test_no_frame_leaves_on_invalid_account_unconfirmed_model_or_unsafe_thread(self):
        for account in (None, {}, {"type": "apiKey"}):
            with self.subTest(account=account), self.assertRaisesRegex(ValueError, "subscription_login_required"):
                self.run_script([INIT, {"id": 2, "result": {"account": account}}])
            self.assertNotIn("turn/start", str(self.sent()))
        for change in (dict(model=None), dict(model="/private/path"), dict(modelProvider="third-party"),
                       dict(thread=dict(id="x", ephemeral=False)), dict(sandbox={"type": "dangerFullAccess"}),
                       dict(sandbox={"type": "readOnly", "networkAccess": True})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_script([INIT, ACCOUNT, dict(id=3, result=dict(THREAD, **change))])
            self.assertNotIn("private prompt", str(self.sent()))

    def test_model_switch_and_account_switch_abort_visual_result(self):
        for event, error in (
            (dict(method="model/rerouted", params=dict(threadId="thread", turnId="turn",
                                                      fromModel=MODEL, toModel="other")), "model_not_confirmed"),
            (dict(method="account/updated", params=dict(authMode="apiKey")), "subscription_login_required"),
            (dict(method="account/updated"), "subscription_login_required"),
        ):
            with self.assertRaisesRegex(ValueError, error):
                self.run_script([*READY, FINAL, event, DONE])

    def test_tool_use_including_early_or_embedded_items_never_returns_success(self):
        for kind in ("commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall",
                     "collabAgentToolCall", "webSearch", "imageView", "imageGeneration"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "unexpected_provider_tool"):
                self.run_script([INIT, ACCOUNT, START, item(kind, method="item/started"), TURN, FINAL, DONE])
        forged = dict(method="turn/completed", params=dict(threadId="thread", turn=dict(
            id="turn", status="completed", items=[{"type": "fileChange"}])))
        with self.assertRaisesRegex(ValueError, "unexpected_provider_tool"):
            self.run_script([*READY, FINAL, forged])

    def test_rejects_server_requests_without_disclosing_any_data(self):
        with self.assertRaisesRegex(ValueError, "unexpected_provider_tool"):
            self.run_script([*READY, dict(id=9, method="item/tool/call", params={}), FINAL, DONE])
        denial = self.sent()[-1]
        self.assertEqual(denial["id"], 9)
        self.assertEqual(denial["error"]["code"], -32601)
        self.assertNotIn("private", str(denial))

    def test_partial_failed_or_malformed_turns_cannot_return_text(self):
        for events in (
            [*READY, FINAL], [*READY, item(phase="commentary", text="draft"), DONE],
            [*READY, item(phase="partial_answer", text="partial"), DONE],
            [*READY, item(text=None), DONE], [*READY, b"not JSON", FINAL, DONE],
            [INIT, ACCOUNT, START, dict(id=4, error={"message": "private details"})],
            [*READY, FINAL, dict(method="turn/completed", params=dict(threadId="thread",
                                                                     turn=dict(id="turn", status="failed")))],
        ):
            with self.assertRaises(ValueError) as exc:
                self.run_script(events)
            self.assertNotIn("private", str(exc.exception))

    def test_stop_and_timeout_terminate_only_the_owned_process(self):
        self.child.stdin.flush.side_effect = self.stopped.set
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            self.run_script([*READY, FINAL, DONE])
        self.kill.assert_called_once_with(self.child.pid, signal.SIGTERM)
        self.assertNotIn("turn/start", str(self.sent()))
        self.stopped.clear()
        self.child.stdin.flush.side_effect = None
        self.child.wait.side_effect = [subprocess.TimeoutExpired("test", 3), 0]
        with patch.object(media, "monotonic", side_effect=[1, 100]), \
                self.assertRaisesRegex(ValueError, "provider_timeout"):
            self.run_script([])
        self.assertEqual(self.kill.call_args_list[-2:], [
            call(self.child.pid, signal.SIGTERM), call(self.child.pid, signal.SIGKILL)])
        self.child.wait.assert_any_call(.15)

    def test_one_job_reuses_process_but_authenticates_and_isolates_each_turn(self):
        followup = [
            {"id": 5, "result": {"status": "unsubscribed"}},
            dict(ACCOUNT, id=6), dict(START, id=7, result=dict(
                THREAD, thread={"id": "next", "ephemeral": True})),
            dict(TURN, id=8),
            item(phase="final_answer", tid="next", text="revised"),
            FINAL, DONE,  # Delayed notifications from the released thread must be ignored.
            dict(DONE, params=dict(DONE["params"], threadId="next")),
        ]
        with media.job():
            self.spawn.assert_not_called()
            self.run_script([*READY, FINAL, DONE, *followup])
            self.kill.assert_not_called()
            result = media.ask("new task", None, 2, self.stopped)
            self.assertEqual(result, ("revised", MODEL))
            self.spawn.assert_called_once()
            first, second = [m for m in self.sent() if m["method"] == "thread/start"]
            self.assertTrue(first["params"]["ephemeral"] and second["params"]["ephemeral"])
            self.assertEqual(second["params"]["model"], MODEL)
            self.assertEqual([m["method"] for m in self.sent()].count("account/read"), 2)
            self.assertEqual([m["params"]["threadId"] for m in self.sent()
                              if m["method"] == "thread/unsubscribe"], ["thread", "next"])
            self.assertNotIn("private prompt", str(self.sent()[-2]))
        self.kill.assert_called_once_with(self.child.pid, signal.SIGTERM)
        self.assertFalse(Path(self.spawn.call_args.kwargs["cwd"]).exists())

    def test_reused_job_blocks_auth_model_or_thread_drift_before_next_upload(self):
        next_thread = dict(THREAD, thread={"id": "next", "ephemeral": True}, model="gpt-changed")
        for suffix, error in (
            ([dict(id=6, result={"account": {"type": "apiKey"}})], "subscription_login_required"),
            ([dict(ACCOUNT, id=6), dict(id=7, result=next_thread)], "model_not_confirmed"),
            ([dict(ACCOUNT, id=6), dict(START, id=7)], "codex_unsafe_thread"),
        ):
            with self.subTest(error=error), media.job():
                self.run_script([*READY, FINAL, DONE, *suffix])
                with self.assertRaisesRegex(ValueError, error):
                    media.ask("do not send", self.clip, 2, self.stopped)
                self.assertNotIn("do not send", str(self.sent()))
                self.assertEqual(sum(m["method"] == "turn/start" for m in self.sent()), 1)

    def test_interrupt_while_uploading_media_does_not_block_on_full_stdin(self):
        release = Event()
        self.kill.side_effect = lambda *_: release.set()

        def write(payload):
            if b"turn/start" in payload:
                self.stopped.set()
                release.wait(timeout=2)
            return len(payload)

        self.child.stdin.write.side_effect = write
        self.child.stdout = io.BytesIO(b"".join(json.dumps(m).encode()+b"\n" for m in READY))
        with media.job():
            with self.assertRaisesRegex(ValueError, "cancelled"):
                media.ask("x" * 5000, self.clip, 2, self.stopped)
            self.assertTrue(release.is_set())
            self.kill.assert_called_once_with(self.child.pid, signal.SIGTERM)

    def test_idle_frames_keep_timing_without_repeated_jpeg_work(self):
        clip = self.clip.repeat(2, axis=0)
        with patch.object(Image, "fromarray", wraps=Image.fromarray) as encode:
            parts = media._inputs("test", clip, 2, self.stopped)
        self.assertEqual(encode.call_count, len(self.clip))
        self.assertEqual(len(parts), len(clip)+1)
        self.assertEqual(parts[1], parts[2])
        self.assertNotEqual(parts[2], parts[3])

    def test_invalid_media_never_launches_or_falls_back(self):
        for frames, rate in ((self.clip[:1], 2), (self.clip[..., :2], 2), (self.clip.astype(float), 2),
                             (self.clip, 0), (self.clip, float("nan"))):
            with self.assertRaisesRegex(ValueError, "invalid_frames"):
                frame_media.ask("codex", "text", frames, self.stopped, fps=rate)
        self.spawn.assert_not_called()

    def test_later_visual_turn_must_match_planner_model_before_acting(self):
        scope = live_goal(dict(goal="Move the phrase", frames=True, planner="codex"))
        with patch("skydive.live.LiveBrowser") as browser, patch("skydive.live.DirectVideo") as source, \
                patch.object(frame_media, "ask", side_effect=[
                    ('{"action":"open","site":0}', MODEL), ('{"action":"click","index":1}', "gpt-other")]):
            browser.return_value.active = False
            browser.return_value.perform.return_value = {"ok": True, "elements": []}
            source.return_value.metadata = {"app": "browser","fps":6}
            source.return_value.read.return_value = self.clip
            runner = LiveRun(scope, type("Engine", (), {"stopped": Event()})(), lambda _: None)
            answer = runner.run()
        self.assertEqual(answer["error"], "model_not_confirmed")
        self.assertFalse(any(c.args[0] == "click" for c in browser.return_value.perform.call_args_list))
