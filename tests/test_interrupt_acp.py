"""Exercise ACP interruption with private in-memory pipes and synthetic JSON-RPC only."""
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
from queue import Queue
import signal
import subprocess
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive.acp import HELIUM, NEON, Session, VIDEO_MODELS


VIDEO = b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x01\x00\x00\x00\x0cmdat\x01\x00\xfe\xff"


class FakeChild:
    """Reuse session and reply IDs across processes to expose stale queue races."""

    def __init__(self, pid, model=HELIUM):
        self.pid = pid
        self.model = model
        self.report = VIDEO_MODELS[model]
        self.embedded = True
        self.defer_eof = False
        self.pipe = Queue()
        self.sent = []
        self.started = Event()
        self.done = Event()
        self.block_write = None
        self.on_prompt = None
        self.wire = StringIO()
        self.stdin = Mock()
        self.stdin.write.side_effect = self.wire.write
        self.stdin.flush.side_effect = self.respond
        self.stdout = Mock()
        self.stdout.__iter__ = Mock(side_effect=self.lines)
        self.poll = Mock(return_value=None)
        self.wait = Mock(side_effect=self.exit)
        self.terminate = Mock()
        self.kill = Mock()

    def lines(self):
        try:
            yield from iter(self.pipe.get, None)
        finally:
            self.done.set()

    def emit(self, **fields):
        self.pipe.put(json.dumps(dict(jsonrpc="2.0", **fields)) + "\n")

    def update(self, kind, **fields):
        self.emit(method="session/update", params=dict(
            sessionId="synthetic", update=dict(sessionUpdate=kind, **fields)))

    def chunk(self, text):
        self.update("agent_message_chunk", content=dict(type="text", text=text))

    def complete(self, text):
        self.chunk(text)
        self.emit(id=self.sent[-1]["id"], result={"stopReason": "end_turn"})

    def exit(self, *_):
        if not self.defer_eof:
            self.pipe.put(None)
        self.poll.return_value = 0

    def respond(self):
        packet = json.loads(self.wire.getvalue())
        self.wire.seek(0)
        self.wire.truncate()
        self.sent.append(packet)
        method = packet.get("method")
        if method == "session/prompt":
            self.started.set()
            if self.block_write:
                self.block_write.wait(2)
            if self.on_prompt:
                self.on_prompt()
            return
        if method == "initialize":
            result = {"agentCapabilities": {"promptCapabilities": {"embeddedContext": self.embedded}}}
        elif method == "session/new":
            result = {"sessionId": "synthetic", "models": {"availableModels": [{"modelId": self.model}]}}
        elif method == "session/set_model":
            result = {}
        elif method == "session/set_config_option":
            result = {"configOptions": [{"id": "model", "currentValue": self.report[0]},
                                       {"id": "thought_level", "currentValue": self.report[1]}]}
        else:
            return
        self.emit(id=packet["id"], result=result)


class SteeringTests(TestCase):
    def setUp(self):
        self.stopped = Event()
        self.interrupt = Event()
        self.first = FakeChild(111)
        self.second = FakeChild(222)
        self.spawn = self.stub("skydive.acp.subprocess.Popen", side_effect=[self.first, self.second])
        self.signal = self.stub("skydive.acp.os.killpg")
        for child in (self.first, self.second):
            self.addCleanup(child.pipe.put, None)

    def stub(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def open(self, model=HELIUM):
        session = Session("fake-profile", "fake-directory", model=model, stopped=self.stopped)
        self.addCleanup(session.close)
        return session

    def test_cancel_waiting_turn_then_reverify_same_model_and_drop_old_reader(self):
        self.first.defer_eof = True
        client = self.open()
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(client.ask, "discard", video=VIDEO, interrupt=self.interrupt)
            self.assertTrue(self.first.started.wait(1))
            self.first.chunk("partial")
            self.interrupt.set()
            with self.assertRaisesRegex(ValueError, "^interrupted$"):
                future.result(timeout=1)
            self.assertTrue(client.needs_reset)
            self.assertEqual(client.turns, 0)
            self.assertFalse(client.parts)
            cancel = self.first.sent[-1]
            self.assertEqual(cancel["method"], "session/cancel")
            self.assertNotIn("id", cancel)
            self.assertEqual(cancel["params"]["sessionId"], "synthetic")
            self.signal.assert_called_once_with(self.first.pid, signal.SIGTERM)
            self.assertEqual(self.spawn.call_count, 1)

            resumed = worker.submit(client.ask, "revised", video=VIDEO, interrupt=Event())
            self.assertTrue(self.second.started.wait(1))
            # Deliver a late tool event, text, success and EOF after the new reader starts.
            self.first.update("tool_call")
            self.first.chunk("stale")
            self.first.emit(id=5, result={"stopReason": "end_turn"})
            self.first.pipe.put(None)
            self.assertTrue(self.first.done.wait(1))
            self.second.complete("fresh")
            self.assertEqual(resumed.result(timeout=1), "fresh")
        self.assertFalse(client.needs_reset)
        self.assertEqual(client.turns, 1)
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.spawn.call_args_list[0], self.spawn.call_args_list[1])
        self.assertEqual(self.second.sent[2]["params"]["modelId"], HELIUM)
        self.assertEqual(self.second.sent[3]["params"]["value"], "xhigh")
        self.assertNotIn("discard", str(self.second.sent))

    def test_interrupt_during_mp4_write_does_not_wait_for_the_pipe(self):
        release = Event()
        self.first.block_write = release
        self.signal.side_effect = lambda *_: release.set()
        session = self.open()
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(session.ask, "discard", video=VIDEO, interrupt=self.interrupt)
            self.assertTrue(self.first.started.wait(1))
            self.interrupt.set()
            with self.assertRaisesRegex(ValueError, "^interrupted$"):
                pending.result(timeout=1)
        self.assertTrue(release.is_set())
        self.assertTrue(session.needs_reset)

    def test_interrupt_drops_already_buffered_response_and_preserves_completed_count(self):
        client = self.open()
        self.first.on_prompt = lambda: self.first.complete("done")
        self.assertEqual(client.ask("first", interrupt=Event()), "done")

        def complete_then_interrupt():
            self.first.complete("must not be returned")
            self.interrupt.set()

        self.first.on_prompt = complete_then_interrupt
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            client.ask("discard", interrupt=self.interrupt)
        self.assertEqual(client.turns, 1)
        self.second.on_prompt = lambda: self.second.complete("new")
        self.assertEqual(client.ask("next"), "new")
        self.assertEqual(client.turns, 2)

    def test_new_session_must_confirm_neon_again_and_cannot_downgrade(self):
        self.first.model = self.second.model = NEON
        self.first.report = VIDEO_MODELS[NEON]
        self.second.report = VIDEO_MODELS[HELIUM]
        client = self.open(NEON)
        self.interrupt.set()
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            client.ask("early", interrupt=self.interrupt)
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.ask("revised", interrupt=Event())
        self.assertEqual(self.second.sent[2]["params"]["modelId"], NEON)
        self.assertEqual(self.second.sent[3]["params"]["value"], "high")
        self.assertFalse(self.first.started.is_set())
        self.assertFalse(self.second.started.is_set())

    def test_next_session_rechecks_media_and_denies_tools(self):
        self.second.embedded = False
        client = self.open()
        self.interrupt.set()
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            client.ask("old", interrupt=self.interrupt)
        with self.assertRaisesRegex(ValueError, "^video_transport_unavailable$"):
            client.ask("new", video=VIDEO, interrupt=Event())
        self.assertFalse(self.second.started.is_set())
        self.second.on_prompt = lambda: self.second.update("tool_call_update")
        with self.assertRaisesRegex(ValueError, "^unexpected_provider_tool$"):
            client.ask("explicit text turn", interrupt=Event())

    def test_permanent_stop_wins_and_close_is_idempotent(self):
        client = self.open()
        self.interrupt.set()
        self.stopped.set()
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            client.ask("no", interrupt=self.interrupt)
        self.assertFalse(client.needs_reset)
        client.close()
        client.close()
        self.signal.assert_called_once_with(self.first.pid, signal.SIGTERM)
        self.stopped.clear()
        with self.assertRaisesRegex(ValueError, "^acp_closed$"):
            client.ask("no", interrupt=Event())
        self.spawn.assert_called_once()

    def test_unresponsive_child_group_is_reaped_before_replacement(self):
        client = self.open()

        def delayed_exit(*args):
            if args:
                raise subprocess.TimeoutExpired("fake", .1)
            self.first.exit()

        self.first.wait.side_effect = delayed_exit
        self.interrupt.set()
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            client.ask("discard", interrupt=self.interrupt)
        self.assertEqual(self.signal.call_args_list, [
            call(self.first.pid, signal.SIGTERM), call(self.first.pid, signal.SIGKILL)])
        self.assertEqual(self.first.wait.call_count, 2)
