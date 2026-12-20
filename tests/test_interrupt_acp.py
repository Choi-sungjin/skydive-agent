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

    def interrupt_and_prepare(self, model=HELIUM):
        client = self.open(model)
        self.assertFalse(client.prewarm_retry())
        self.first.on_prompt = self.interrupt.set
        with self.assertRaisesRegex(ValueError, "^interrupted$"):
            client.ask("discard", video=VIDEO, interrupt=self.interrupt)
        self.assertTrue(client.prewarm_retry())
        self.assertFalse(client.prewarm_retry())
        return client

    def wait_for_setup(self, client):
        worker = client._preparation.worker
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertTrue(client.needs_reset)
        self.assertFalse(self.second.started.is_set())
        self.assertEqual(client.turns, 0)

    def stall_setup(self):
        waiting = Event()

        def pause_before_reply():
            waiting.set()
            # Withhold the initialize response until cancellation.

        self.second.stdin.flush.side_effect = pause_before_reply
        client = self.interrupt_and_prepare()
        self.assertTrue(waiting.wait(1))
        return client

    def test_preparation_only_performs_the_handshake_then_reuses_the_verified_model(self):
        self.first.model = self.second.model = NEON
        self.first.report = self.second.report = VIDEO_MODELS[NEON]
        client = self.interrupt_and_prepare(NEON)
        self.wait_for_setup(client)
        self.assertEqual(self.spawn.call_args_list[0], self.spawn.call_args_list[1])
        self.assertEqual([p["method"] for p in self.second.sent], [
            "initialize", "session/new", "session/set_model", "session/set_config_option"])
        self.assertEqual(self.second.sent[2]["params"]["modelId"], NEON)
        self.assertEqual(self.second.sent[3]["params"]["value"], "high")
        self.assertNotIn("discard", str(self.second.sent))
        self.assertNotIn("blob", str(self.second.sent))
        self.second.on_prompt = lambda: self.second.complete("new")
        self.assertEqual(client.ask("updated", video=VIDEO, interrupt=Event()), "new")
        self.assertEqual(client.turns, 1)
        self.assertEqual(client.settings, dict(model="gemini-4-neon", thought_level="high"))
        self.assertFalse(client.needs_reset)
        self.assertFalse(client.prewarm_retry())
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual([p["method"] for p in self.second.sent].count("session/prompt"), 1)

    def test_skipped_retry_no_extra_process_and_no_new_prompt(self):
        client = self.open()
        self.first.on_prompt = self.interrupt.set
        with self.assertRaisesRegex(ValueError, "interrupted"):
            client.ask("old", interrupt=self.interrupt)
        self.stopped.set()
        self.assertFalse(client.prewarm_retry())
        client.close()
        self.assertFalse(client.prewarm_retry())
        self.spawn.assert_called_once()

    def test_stop_during_preparation_cancels_even_without_a_new_ask(self):
        client = self.stall_setup()
        self.stopped.set()
        self.wait_for_setup(client)
        self.assertTrue(self.second.done.wait(1))
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            client.ask("never", interrupt=Event())
        self.second.wait.assert_called_once()
        self.assertFalse(self.second.started.is_set())

    def test_close_reaps_in_progress_setup_once(self):
        client = self.stall_setup()
        worker = client._preparation.worker
        client.close()
        client.close()
        self.assertFalse(worker.is_alive())
        self.second.wait.assert_called_once()
        self.assertEqual(self.signal.call_args_list, [
            call(self.first.pid, signal.SIGTERM), call(self.second.pid, signal.SIGTERM)])
        self.assertFalse(self.second.started.is_set())

    def test_unused_ready_process_is_reaped_without_prompt_or_cancel_rpc(self):
        client = self.interrupt_and_prepare()
        self.wait_for_setup(client)
        client.close()
        self.assertEqual(len(self.second.sent), 4)
        self.second.wait.assert_called_once()
        self.assertTrue(self.second.done.wait(1))

    def test_reinterruption_while_waiting_for_setup_discards_the_new_process(self):
        client = self.stall_setup()
        new_interrupt = Event()
        with ThreadPoolExecutor(max_workers=1) as worker:
            reply = worker.submit(client.ask, "outdated", video=VIDEO, interrupt=new_interrupt)
            new_interrupt.set()
            with self.assertRaisesRegex(ValueError, "^interrupted$"):
                reply.result(timeout=1)
        self.assertTrue(client.needs_reset)
        self.assertFalse(self.second.started.is_set())
        self.second.wait.assert_called_once()

    def test_bad_prepared_model_does_not_retry_or_send_input(self):
        self.second.report = VIDEO_MODELS[NEON]
        client = self.interrupt_and_prepare()
        self.wait_for_setup(client)
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.ask("never", video=VIDEO, interrupt=Event())
        self.assertFalse(client.prewarm_retry())
        self.assertEqual(self.spawn.call_count, 2)
        self.assertFalse(self.second.started.is_set())

    def test_missing_media_support_cannot_be_downgraded_to_text_after_preparation(self):
        self.second.embedded = False
        client = self.interrupt_and_prepare()
        self.wait_for_setup(client)
        with self.assertRaisesRegex(ValueError, "^video_transport_unavailable$"):
            client.ask("never", interrupt=Event())
        self.assertFalse(self.second.started.is_set())
        self.second.wait.assert_called_once()

    def test_idle_model_drift_blocks_the_next_upload(self):
        client = self.interrupt_and_prepare()
        self.wait_for_setup(client)
        update = dict(sessionUpdate="config_option_update",
                      configOptions=[dict(id="thought_level", currentValue="low")])
        client._preparation.connection.frames.put(dict(
            jsonrpc="2.0", method="session/update", params=dict(sessionId="synthetic", update=update)))
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.ask("never", video=VIDEO, interrupt=Event())
        self.assertFalse(self.second.started.is_set())
        self.second.wait.assert_called_once()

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

    def test_concurrent_visual_refresh_uses_isolated_same_profile_and_discards_stale_history(self):
        from skydive import rolling

        client = self.open()
        self.second.on_prompt = lambda: self.second.complete("updated")
        self.first.on_prompt = lambda: self.first.chunk("obsolete")
        later = VIDEO + b"later"
        meta = {"age_ms": 2, "frames": 3}
        log = []

        def invoke(packet, stop, fresh):
            if fresh:
                return client.alternate("latest", packet[0], stop)
            return client.ask("primary", video=packet[0], interrupt=stop)

        with patch.object(rolling, "FIRST_CHECK", 0.02):
            result = rolling.decide(
                HELIUM, self.interrupt, (VIDEO, {}), invoke=invoke,
                changed=lambda: 0.02 if self.first.started.wait(1) else 0.0,
                capture=lambda: (later, meta), journal=log,
            )
        self.assertEqual(result, ("updated", meta))
        self.assertTrue(log[0]["sent"] and log[0]["replied"] and log[0]["selected"])
        self.assertEqual(self.spawn.call_args_list[0], self.spawn.call_args_list[1])
        self.assertEqual(self.first.sent[2:4], self.second.sent[2:4])
        self.assertNotIn("primary", str(self.second.sent))
        self.assertNotIn("latest", str(self.first.sent))
        self.assertTrue(self.first.done.is_set() and self.second.done.is_set())
        self.assertFalse(client.parts)
        client.accept_alternate(0)
        self.assertEqual(client.turns, 1)
        self.assertTrue(client.needs_reset)

    def test_secondary_cannot_use_unverified_model_or_request_tools(self):
        self.second.report = VIDEO_MODELS[NEON]
        client = self.open()
        with self.assertRaisesRegex(ValueError, "^model_not_confirmed$"):
            client.alternate("sensitive", VIDEO, Event())
        self.assertFalse(self.second.started.is_set())
        self.assertNotIn("sensitive", str(self.second.sent))
        self.assertFalse(self.first.done.is_set())
        self.assertTrue(self.second.done.is_set())
