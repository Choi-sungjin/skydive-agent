"""Exercise the actual ACP client against recorded-format, synthetic JSON lines."""
from io import StringIO
import json
import signal
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from skydive.acp import HELIUM, Session


def result(number, **body):
    return {"id": number, "result": body}


def options(**values):
    return {"configOptions": [{"id": key, "currentValue": value} for key, value in values.items()]}


def update(kind, sid="local", **body):
    return {"method": "session/update",
            "params": {"sessionId": sid, "update": {"sessionUpdate": kind, **body}}}


def chunk(text, sid="local"):
    return update("agent_message_chunk", sid, content={"type": "text", "text": text})


def handshake(offered=(HELIUM,), **defaults):
    return [result(1, protocolVersion=1),
            result(2, sessionId="local", models={"availableModels": [{"modelId": m} for m in offered]},
                   **options(**defaults))]


CONFIRMED = {"model": "gemini-helium", "thought_level": "xhigh"}
READY = [*handshake(model="other", thought_level="low"), result(3), result(4, **options(**CONFIRMED))]


class ACPTests(TestCase):
    def setUp(self):
        # Never execute agy, read a real profile, or signal any OS process.
        self.spawn = self.stub("skydive.acp.subprocess.Popen")
        self.kill = self.stub("skydive.acp.os.killpg")
        self.process = self.spawn.return_value
        self.process.poll.return_value = None
        self.process.pid = 12345
        self.wire = StringIO()
        self.process.stdin.write.side_effect = self.wire.write

    def stub(self, name):
        handle = patch(name)
        self.addCleanup(handle.stop)
        return handle.start()

    def connect(self, frames, **kwargs):
        raw = "".join(json.dumps({"jsonrpc": "2.0", **frame}) + "\n" for frame in frames)
        self.process.stdout = StringIO(raw)
        kwargs.setdefault("model", HELIUM)
        session = Session("test-profile", "/test/work", **kwargs)
        self.addCleanup(session.close)
        return session

    def sent(self):
        return [json.loads(line) for line in self.wire.getvalue().splitlines()]

    def test_explicit_selection_readback_and_session_reuse(self):
        client = self.connect([*READY, chunk("첫 "), chunk("응답"), result(5, stopReason="end_turn"),
                               chunk("다음"), result(6, stopReason="end_turn")])
        self.assertEqual(client.settings, CONFIRMED)
        self.assertEqual(client.ask("one"), "첫 응답")
        self.assertEqual(client.ask("two"), "다음")
        self.assertEqual(client.turns, 2)
        self.spawn.assert_called_once()
        argv = self.spawn.call_args.args[0]
        self.assertIn("--sandbox", argv)
        self.assertIn("--include-default-customizations=false", argv)
        expected = [
            ("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
            ("session/new", {"cwd": "/test/work", "mcpServers": []}),
            ("session/set_model", {"sessionId": "local", "modelId": "gemini-helium-xhigh"}),
            ("session/set_config_option", {"sessionId": "local", "configId": "thought_level",
                                           "value": "xhigh"}),
            ("session/prompt", {"sessionId": "local", "prompt": [{"type": "text", "text": "one"}]}),
            ("session/prompt", {"sessionId": "local", "prompt": [{"type": "text", "text": "two"}]}),
        ]
        self.assertEqual(self.sent(), [
            {"jsonrpc": "2.0", "id": i, "method": verb, "params": params}
            for i, (verb, params) in enumerate(expected, 1)
        ])

    def test_default_session_does_not_force_helium(self):
        client = self.connect([*handshake((), model="default"), chunk("ok"), result(3, stopReason="end_turn")],
                              model=None)
        self.assertEqual(client.ask("test"), "ok")
        self.assertEqual(client.settings, {"model": "default"})
        self.assertEqual([r["method"] for r in self.sent()], ["initialize", "session/new", "session/prompt"])

    def test_unavailable_model_never_falls_back_even_if_defaults_match(self):
        with self.assertRaisesRegex(ValueError, "^model_unavailable$"):
            self.connect(handshake(("gemini-helium", "gemini-helium-high"), **CONFIRMED))
        self.assertEqual([r["method"] for r in self.sent()], ["initialize", "session/new"])
        self.process.terminate.assert_called_once()
        self.process.stdin.close.assert_called_once()
        self.assertTrue(self.process.stdout.closed)

    def test_rejected_selection_or_setting_aborts_without_prompt(self):
        for number in (3, 4):
            with self.subTest(request=number):
                self.wire.seek(0)
                self.wire.truncate()
                rejection = {"id": number, "error": {"code": -32602, "message": "private diagnostics"}}
                with self.assertRaisesRegex(ValueError, "^acp_error$"):
                    self.connect([*READY[:number - 1], rejection])
                self.assertEqual(len(self.sent()), number)
                self.assertNotIn("session/prompt", self.wire.getvalue())

    def test_confirmation_must_be_fresh_complete_unique_and_exact(self):
        duplicate = options(**CONFIRMED)
        duplicate["configOptions"].insert(0, {"id": "model", "currentValue": "other"})
        for report in ({}, options(model="gemini-helium"), options(thought_level="xhigh"), duplicate,
                       options(model="gemini-helium", thought_level="high"),
                       options(model="other", thought_level="xhigh"), {"configOptions": None}):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
                self.connect([*handshake(**CONFIRMED), result(3),
                              update("config_option_update", **options(**CONFIRMED)), result(4, **report)])
        self.assertNotIn("session/prompt", self.wire.getvalue())

    def test_model_drift_during_turn_invalidates_output(self):
        low = update("config_option_update", **options(thought_level="low"))
        restored = update("config_option_update", **options(**CONFIRMED))
        client = self.connect([*READY, chunk("discard"), low, restored, result(5, stopReason="end_turn")])
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.ask("one")
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.ask("two")
        self.assertEqual(client.turns, 0)
        self.assertEqual(sum(r["method"] == "session/prompt" for r in self.sent()), 1)

    def test_stopped_before_session_prevents_spawn(self):
        stopped = Event()
        stopped.set()
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            self.connect([], stopped=stopped)
        self.spawn.assert_not_called()

    def test_stopped_before_turn_sends_no_prompt(self):
        stopped = Event()
        client = self.connect(READY, stopped=stopped)
        stopped.set()
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            client.ask("sensitive prompt")
        self.assertNotIn("sensitive prompt", self.wire.getvalue())

    def test_cancellation_during_setup_closes_owned_process_group(self):
        stopped = Event()

        def cancel_on_set_model(packet):
            if "session/set_model" in packet:
                stopped.set()
            return self.wire.write(packet)

        self.process.stdin.write.side_effect = cancel_on_set_model
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            self.connect(READY, stopped=stopped)
        self.assertTrue(self.spawn.call_args.kwargs["start_new_session"])
        self.kill.assert_called_once_with(self.process.pid, signal.SIGTERM)
        self.assertNotIn("session/set_config_option", self.wire.getvalue())

    def test_cancellation_during_prompt_discards_buffered_reply(self):
        stopped = Event()
        client = self.connect([*READY, chunk("pending reply"), result(5, stopReason="end_turn")],
                              stopped=stopped)
        self.process.stdin.flush.side_effect = stopped.set
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            client.ask("test")
        self.assertEqual(client.turns, 0)

    def test_client_requests_denied_and_foreign_session_updates_ignored(self):
        ops = ("fs/read_text_file", "fs/write_text_file", "terminal/create", "session/request_permission")
        requests = [{"id": verb, "method": verb, "params": {"sessionId": "local"}} for verb in ops]
        fake = dict(chunk("injected"), method="unrecognized")
        client = self.connect([*READY, *requests, chunk("other", sid="other"), fake,
                               chunk("safe"), result(5, stopReason="end_turn")])
        self.assertEqual(client.ask("read"), "safe")
        self.assertEqual(self.sent()[5:], [
            {"jsonrpc": "2.0", "id": verb, "error": {"code": -32601, "message": "Unavailable"}}
            for verb in ops
        ])

    def test_provider_tool_invocations_are_rejected(self):
        for kind in ("tool_call", "tool_call_update"):
            with self.subTest(kind=kind):
                client = self.connect([*READY, update(kind), chunk("bad"), result(5, stopReason="end_turn")])
                with self.assertRaisesRegex(ValueError, "^unexpected_provider_tool$"):
                    client.ask("test")
                self.assertEqual(client.turns, 0)

    def test_no_partial_reply_after_early_exit_or_invalid_stop_reason(self):
        for frames, code in (([chunk("unfinished")], "acp_closed"),
                             ([chunk("partial"), result(5, stopReason="cancelled")], "incomplete"),
                             ([chunk("   "), result(5, stopReason="end_turn")], "incomplete")):
            with self.subTest(code=code):
                client = self.connect([*READY, *frames])
                with self.assertRaisesRegex(ValueError, f"^{code}$"):
                    client.ask("test")
                self.assertEqual(client.turns, 0)
