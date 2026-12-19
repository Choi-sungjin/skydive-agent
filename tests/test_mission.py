"""Offline missions. No model calls, browser, screen capture, filesystem output or GUI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import agent, goals, mcp
from skydive.decisions import Planner
from skydive.inbox import Inbox, LABEL
from skydive.mission import Run
from skydive.perception import temporal_labels
from skydive.safety import Gate


SCOPE = dict(planner="codex", goal="두 자료를 비교해 짧은 문서를 만들어 주세요.")
URLS = ["https://example.com/one", "https://example.org/two"]
TEXT = "관찰 결과\n비공개 테스트 본문입니다."
FINISH = dict(action="finish", summary="검토를 마쳤습니다.")
NOTE = dict(action="note", text=TEXT)
PDF = dict(action="pdf", text=TEXT)
READ = dict(action="read", source=1)
FOLDER = Path("/mock/0123456789abcdef")
NAMES = {"note": "Skydive-aabbccdd.txt", "pdf": "Skydive-11223344.pdf"}


class ScopeTests(TestCase):
    def test_reviewed_goal_cannot_be_mutated_by_the_caller(self):
        args = dict(SCOPE, sources=URLS.copy(), outputs=["note"], required=["관찰"])
        scope = goals.mission(args)
        args["sources"].clear()
        scope.wire()["outputs"].append("pdf")
        self.assertEqual(scope.sources, tuple(URLS))
        self.assertEqual(scope.outputs, ("note",))
        self.assertEqual(goals.mission(scope.wire()), scope)
        self.assertIn(URLS[0], scope.describe())
        self.assertIn("관찰", scope.describe())

    def test_rejects_unreviewable_sources_and_scope_changes(self):
        urls = ["http://example.org", "https://localhost", "https://127.0.0.1",
                "file:///tmp/test", "https://user@example.com", "https://host.internal",
                "https://example.com:9000", "https://example.org/" + "a" * 501, None]
        invalid = [dict(sources=[url]) for url in urls]
        invalid.extend([dict(sources=URLS * 2), dict(sources=[URLS[0]] * 2),
                        dict(outputs=["finder"]), dict(outputs=["note", "note"]),
                        dict(outputs=["note", "terminal"]), dict(planner="local"),
                        dict(planner="unknown"), dict(goal=" "), dict(required=[""]),
                        dict(required=["x"] * 7), dict(motion_test=1), dict(approve=True)])
        with patch("skydive.agent.request") as send:
            for args in invalid:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    agent.call("skydive_mission", dict(SCOPE, **args))
            send.assert_not_called()

    def test_mcp_and_json_both_queue_immutable_missions(self):
        gate = Gate()
        gate.ready()
        desk = Inbox(gate, ["workspace"])
        tool = dict(name="skydive_mission", arguments=dict(SCOPE, sources=URLS, motion_test=True))
        session = mcp.Session(agent.TOOLS, agent.call)
        session.handle(dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
            protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="Reviewer", version="1"))))
        session.handle(dict(jsonrpc="2.0", method="notifications/initialized"))
        out = StringIO()
        with patch("skydive.agent.request", side_effect=desk.handle):
            response = session.handle(dict(jsonrpc="2.0", id=2, method="tools/call", params=tool))
            with patch("sys.argv", ["run-agent", "json"]), redirect_stdout(out), \
                    patch("skydive.agent.read_stdin", return_value=json.dumps(tool)):
                self.assertEqual(agent.main(), 0)
            first = response["result"]["structuredContent"]
            second = json.loads(out.getvalue())
            self.assertNotEqual(first["request_id"], second["request_id"])
            for reply in (first, second):
                self.assertTrue(reply["approval_required"])
                self.assertEqual(reply["request"]["state"], "pending")
                self.assertNotIn(SCOPE["goal"], str(reply))
            ticket, other = desk.pending()
            self.assertIsInstance(ticket.command, goals.Mission)
            self.assertEqual(ticket.command, other.command)
            self.assertEqual(ticket.agent, "Reviewer")
            self.assertTrue(desk.claim(ticket))
            desk.update(ticket, {"step": 2, "phase": "watching"})
            row = agent.call("skydive_result", {"request_id": first["request_id"]})["request"]
            self.assertEqual(row["progress"]["step"], 2)
            self.assertEqual(other.state, "pending")
            self.assertEqual(desk.handle({"op": "results"})["requests"], [])

    def test_planner_reuses_session_rejects_duplicate_keys_and_closes(self):
        with patch("skydive.decisions.drivers.command", return_value=(["", "", "", "profile"], {})), \
                patch("skydive.decisions.Session") as session:
            client = session.return_value
            client.settings = {"model": "gemini-helium", "thought_level": "xhigh"}
            client.ask.side_effect = ['```json\n{"action":"observe"}\n```',
                                      '{"action":"finish","action":"blocked"}']
            with Planner("gemini-helium-xhigh", Event()) as planner:
                self.assertEqual(planner.decide({}), {"action": "observe"})
                with self.assertRaises(ValueError):
                    planner.decide({})
                self.assertEqual(planner.settings, client.settings)
                self.assertEqual(planner.turns, 2)
            session.assert_called_once()
            client.close.assert_called_once()

    def test_frame_labels_preserve_time_without_guessing(self):
        rows = [{"frame": 2, "lines": ["B 39", "A 1O", "A 1", "A 234", "press 4455"]},
                {"frame": 7, "lines": ["a42"]}]
        self.assertEqual(temporal_labels(rows), [
            {"frame": 2, "label": "B", "digits": "39"},
            {"frame": 7, "label": "A", "digits": "42"}])


class MissionTests(TestCase):
    def stub(self, target, **kwargs):
        p = patch(target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.engine = Mock(stopped=Event())
        self.engine._native.return_value = {"ok": True}
        self.browser = self.stub("skydive.mission.Browser").return_value
        self.browser.process_id.return_value = 42
        self.browser.perform.return_value = {"ok": True}
        self.browser.open_workbench.return_value = {"ok": True}
        self.ws = self.stub("skydive.mission.Workspace").return_value
        self.ws.directory = FOLDER
        self.ws.files = {}
        self.ws.write_note.side_effect = lambda text: self.create("note")
        self.ws.make_pdf.side_effect = lambda text: self.create("pdf")
        self.ws.verify.side_effect = self.document
        self.ws.focus.side_effect = self.document
        self.ws.reveal.side_effect = lambda kind: dict(self.document(kind), app="finder", selected=True)
        self.query = self.stub("skydive.decisions.drivers.query")
        self.video = self.stub("skydive.perception.video.WindowVideo")
        self.stream = self.video.return_value
        self.stream.count = 0
        self.stream.done.is_set.return_value = False
        self.stream.clip.return_value = (object(), 12)
        self.ocr = self.stub("skydive.perception.timeline", return_value=[])
        self.stub("skydive.perception.video.describe", return_value="untrusted caption")
        self.events = []
        self.states = []

    def document(self, kind):
        app = "editor" if kind == "note" else "preview"
        receipt = dict(ok=True, app=app, file=self.ws.files[kind].name, verified=True)
        if kind == "pdf":
            receipt["pages"] = 1
        return receipt

    def create(self, kind):
        self.ws.files[kind] = FOLDER / NAMES[kind]
        return self.document(kind)

    def execute(self, decisions, **scope):
        choices = iter(decisions)

        def respond(name, prompt, **kwargs):
            state = json.loads(prompt.splitlines()[-1])
            self.states.append(state)
            choice = next(choices, {"action": "blocked"})
            return choice(state) if callable(choice) else choice

        self.query.side_effect = respond
        return Run(goals.mission(dict(SCOPE, **scope)), self.engine, self.events.append).run()

    def test_out_of_order_reading_then_reviewed_note_pdf_and_finder(self):
        def page():
            return dict(ok=True, url=self.browser.perform.call_args.kwargs["text"],
                        title="Public page", heading="Details", paragraphs=["untrusted source text"])

        def read_remaining(state):
            self.assertNotIn("note", state["allowed"])
            self.assertEqual(list(state["read_sources"]), ["2"])
            return READ

        self.browser.read_page.side_effect = page
        receipt = self.execute([FINISH, dict(action="read", source=2), read_remaining,
                                dict(action="note", text="Missing the required word"), NOTE,
                                dict(action="pdf", copy_note=True), dict(action="focus", kind="note"),
                                dict(action="reveal", kind="pdf"), FINISH],
                               sources=URLS, required=["관찰"])
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(self.states[1]["error"], "action_not_permitted")
        self.assertEqual(self.states[4]["error"], "missing_required_phrase")
        self.assertEqual(receipt["verified"], ["finder", "note", "pdf"])
        self.assertEqual(receipt["artifacts"], {k: f"{FOLDER.name}/{v}" for k, v in NAMES.items()})
        self.assertEqual([c.kwargs["text"] for c in self.browser.perform.call_args_list], URLS[::-1])
        self.ws.write_note.assert_called_once()
        self.ws.make_pdf.assert_called_once_with(self.ws.write_note.call_args.args[0])
        self.assertIn(URLS[0], self.ws.make_pdf.call_args.args[0])
        self.assertIn(call("editor", browser_pid=None, document=NAMES["note"]), self.video.call_args_list)
        self.assertIn(call("preview", browser_pid=None, document=NAMES["pdf"]), self.video.call_args_list)
        self.assertIn(call("browser", browser_pid=42, document=None), self.video.call_args_list)
        self.assertEqual(receipt["video_clips"], len(receipt["video"]))
        for private in ("untrusted caption", "untrusted source text", TEXT, "/mock/"):
            self.assertNotIn(private, str(receipt))
        self.browser.close.assert_called_once()
        self.stream.close.assert_called()

    def test_missing_evidence_requires_observation_and_wrong_answer_requires_reset(self):
        first = [{"frame": 1, "lines": ["B 39"]}]
        both = first + [{"frame": 5, "lines": ["A 42"]}]
        self.ocr.side_effect = [first] + [both] * 12
        outcomes = iter(["Skydive · Workbench", "Skydive · Verified"])
        typed = []

        def operate(action, **args):
            self.assertRegex(args["agent"], "^" + LABEL + "$")
            if action == "inspect":
                return dict(ok=True, snapshot="revision", elements=[
                    {"index": i, "label": s} for i, s in enumerate(["Entry", "Verify", "Reset"], 1)])
            self.assertEqual(args["snapshot"], "revision")
            if action == "type":
                typed.append(args["text"])
            return dict(ok=True, title=next(outcomes) if args["index"] == 2 else "Workbench")

        def use_evidence(state):
            digits = {r["label"]: r["digits"] for r in state["latest_video"]["sequence"]}
            return dict(action="enter", value=digits["A"] + digits["B"])

        def recover(state):
            self.assertEqual(state["motion"], "wrong")
            self.assertNotIn("pdf", state["allowed"])
            return {"action": "reset"}

        self.browser.perform.side_effect = operate
        result = self.execute([{"action": "workbench"}, {"action": "enter", "value": "7739"},
                               {"action": "observe"}, use_evidence, {"action": "verify"}, recover,
                               use_evidence, {"action": "verify"}, PDF, FINISH],
                              planner="claude-team", motion_test=True, outputs=["pdf"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(typed, ["4239", "4239"])
        self.assertEqual(self.states[2]["error"], "observe_again_missing_temporal_evidence")
        self.assertEqual(result["verified"], ["motion", "pdf"])
        self.assertEqual(result["motion_evidence"], temporal_labels(both))
        self.ws.write_note.assert_not_called()
        self.ws.reveal.assert_not_called()

    def test_bad_actions_and_extra_parameters_cannot_reach_an_adapter(self):
        receipt = self.execute([dict(action="open", url=URLS[0]), dict(NOTE, path="outside.txt"),
                                {"action": "pdf", "copy_note": True}])
        self.assertFalse(receipt["ok"])
        self.assertEqual([s["error"] for s in receipt["steps"]], [
            "action_not_permitted", "invalid_action_parameters", "verified_note_required"])
        self.browser.perform.assert_not_called()
        self.ws.write_note.assert_not_called()
        self.ws.make_pdf.assert_not_called()
        self.video.assert_not_called()

    def test_refuses_non_numeric_or_out_of_scope_source(self):
        result = self.execute([dict(READ, source=n) for n in (True, 0, 2)], sources=URLS[:1])
        self.assertEqual(result["error"], "source_not_approved")
        self.browser.perform.assert_not_called()

    def test_stopped_during_planning_prevents_file_creation(self):
        def halt(_):
            self.engine.stopped.set()
            return NOTE

        result = self.execute([halt], outputs=["note"])
        self.assertEqual(result["error"], "cancelled")
        self.ws.write_note.assert_not_called()
        self.video.assert_not_called()

    def test_temporary_stream_failure_reconnects_to_the_same_document(self):
        self.stream.clip.side_effect = [RuntimeError("window_stream_ended"), (object(), 12)]
        receipt = self.execute([NOTE, FINISH], outputs=["note"])
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(self.video.call_count, 2)
        self.assertEqual(self.video.call_args_list[0], self.video.call_args_list[1])
        self.assertTrue(any(e["phase"] == "retry" for e in self.events))

    def test_permission_denial_cannot_be_reported_as_success(self):
        self.stream.clip.side_effect = RuntimeError("screen_recording_permission_required")
        result = self.execute([NOTE, FINISH], outputs=["note"])
        self.assertEqual(result["error"], "screen_recording_permission_required")
        self.assertEqual(result["verified"], [])
        self.assertFalse(result["ok"])
        self.assertNotIn("note", result["artifacts"])

    def test_finder_must_select_the_verified_file(self):
        self.ws.reveal.side_effect = lambda kind: dict(self.document(kind), app="finder", selected=False)
        result = self.execute([NOTE, dict(action="reveal", kind="note"), FINISH],
                              outputs=["note", "finder"])
        self.assertFalse(result["ok"])
        self.assertNotIn("finder", result["verified"])
        self.assertTrue(any(s.get("error") == "artifact_unverified" for s in result["steps"]))

    def test_provider_tool_request_ends_the_job(self):
        def forbidden(_):
            raise ValueError("unexpected_provider_tool")

        result = self.execute([forbidden, NOTE, FINISH], outputs=["note"])
        self.assertEqual(result["error"], "unexpected_provider_tool")
        self.query.assert_called_once()
        self.ws.write_note.assert_not_called()

    def test_repeated_observation_cannot_bypass_the_turn_limit(self):
        decisions = [NOTE] + [{"action": "observe"}] * goals.LIMIT
        result = self.execute(decisions, outputs=["note"])
        self.assertEqual(result["error"], "step_limit")
        self.assertEqual(result["turns"], goals.LIMIT)

    def test_late_artifact_change_prevents_success(self):
        def finish(_):
            self.ws.verify.side_effect = lambda kind: dict(ok=False, error="artifact_changed")
            return FINISH

        result = self.execute([NOTE, finish], outputs=["note"])
        self.assertFalse(result["ok"])
        self.assertTrue(any(s.get("error") == "artifact_changed" for s in result["steps"]))
        self.assertNotIn("note", result["artifacts"])
        self.assertNotIn("note", result["verified"])

    def test_one_page_preflight_requests_a_rewrite_before_writing(self):
        self.ws.page_count.side_effect = [2, 1]
        result = self.execute([dict(PDF, text=TEXT * 100), PDF, FINISH],
                              goal="보고서를 PDF 한 쪽으로 정리해 주세요.", outputs=["pdf"])
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.states[0]["one_page"])
        self.assertEqual(self.states[1]["error"], "rewrite_shorter_to_fit_one_page")
        self.ws.make_pdf.assert_called_once_with(TEXT)
        self.assertEqual(result["pdf_pages"], 1)

    def test_real_page_count_overrides_successful_preflight(self):
        self.ws.page_count.return_value = 1
        self.ws.verify.side_effect = lambda kind: dict(self.document(kind), pages=2)
        result = self.execute([PDF, FINISH], goal="Make a one-page report.", outputs=["pdf"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["steps"][0]["error"], "pdf_page_limit")
        self.assertNotIn("pdf", result["artifacts"])

    def test_unverified_or_mismatched_file_receipt_is_not_accepted(self):
        self.ws.verify.side_effect = lambda kind: dict(self.document(kind), verified=False, file="other.txt")
        result = self.execute([NOTE, FINISH], outputs=["note"])
        self.assertFalse(result["ok"])
        self.assertNotIn("note", result["verified"])
        self.assertNotIn("note", result["artifacts"])

    def test_receipt_does_not_attest_to_an_unapproved_source(self):
        self.browser.read_page.return_value = dict(ok=True, url=URLS[1], title="Unexpected",
                                                   heading="", paragraphs=["Wrong source"])
        result = self.execute([READ, NOTE, FINISH], outputs=["note"], sources=URLS[:1])
        self.assertFalse(result["ok"])
        self.ws.write_note.assert_not_called()
