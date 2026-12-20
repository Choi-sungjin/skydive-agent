"""Offline tests for live control metadata and explicit video profile selection."""
from io import StringIO
import json
import os
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import call, patch

from skydive.profiles import CLAUDE, CODEX
from skydive import agent, drivers, engine, live, live_scope
from skydive.acp import HELIUM, NEON
from skydive.decisions import Planner
from skydive.inbox import Inbox
from skydive.safety import Gate


GOAL = "연습 창에서 문구를 옮기고\n처리 결과를 알려 주세요."
CONTEXT = "대상은 현재 창입니다.\n오른쪽으로 이동합니다."
WINDOW = dict(pid=90, window=12, bundle="org.example.Mock", name="Mock")
CONTROL_DEFAULTS = (*CODEX, *CLAUDE, "grok")
LOCAL_FRAMES = ("ollama-vl", "muse-glimmer-1.5")
FRAME_PROFILES = (*CONTROL_DEFAULTS, *LOCAL_FRAMES)
VIDEO = {
    HELIUM: ("gemini-first", HELIUM, "gemini-helium", "xhigh"),
    HELIUM + "-2": ("gemini-second", HELIUM, "gemini-helium", "xhigh"),
    "gemini-first": ("gemini-first", NEON, "gemini-4-neon", "high"),
    "gemini-second": ("gemini-second", NEON, "gemini-4-neon", "high"),
}
OPEN = dict(action="open", site=0)
DONE = dict(action="finish", summary="확인을 마쳤습니다.")


class OperatorScopeTests(TestCase):
    def test_private_context_requires_review_and_survives_wire_round_trip(self):
        gate = Gate()
        gate.ready()
        inbox = Inbox(gate, ["workspace"])
        options = dict(goal=GOAL, context=CONTEXT, planner="codex")
        with patch("skydive.agent.request", side_effect=inbox.receive):
            for name in ("skydive_live", "skydive_mission"):
                reply = agent.call(name, options)
                self.assertTrue(reply["approval_required"])
                self.assertEqual(reply["request"]["state"], "pending")
                self.assertNotIn(CONTEXT, str(reply))
        for ticket in inbox.pending():
            self.assertEqual(agent.fields(ticket.command)["context"], CONTEXT)
            self.assertIn(CONTEXT, ticket.command.describe())
        browser, _ = inbox.pending()
        self.assertIn("항목", browser.command.describe())
        self.assertNotIn("MP4", browser.command.describe())

    def test_default_grants_and_disclosed_transports(self):
        scope = live_scope.live_goal(dict(goal=GOAL))
        self.assertTrue(scope.browser)
        self.assertFalse(scope.documents)
        self.assertEqual(scope.windows, ())
        self.assertEqual(scope.planner, HELIUM)
        info = agent.call("skydive_capabilities", {})
        self.assertEqual(set(info["direct_video"]), set(VIDEO))
        self.assertEqual(set(info["direct_frames"]), set(FRAME_PROFILES))
        self.assertEqual(set(info["live_planners"]), set(VIDEO).union(FRAME_PROFILES))
        self.assertNotIn("ollama", drivers.AGENTS)
        self.assertNotIn("ollama", info["mission_planners"])
        for planner in info["live_planners"]:
            scope = live_scope.live_goal(dict(goal=GOAL, planner=planner))
            self.assertEqual("MP4" in scope.describe(), planner in VIDEO)
            self.assertEqual(scope.frames, planner in LOCAL_FRAMES)

    def test_malformed_context_private_targets_and_extra_fields_never_queue(self):
        bad = [dict(context=x) for x in (None, " ", "\x00", "a" * 2001, "\u202eabc", ["text"])]
        bad.extend([dict(windows=[WINDOW]), dict(approve=True), dict(video=False),
                    dict(planner="local"), dict(sites=["https://example.org/login"]),
                    dict(sites=["https://localhost"]), dict(browser=False, documents=False)])
        with patch("skydive.agent.request") as send:
            for args in bad:
                with self.subTest(args=args), self.assertRaises(ValueError):
                    agent.call("skydive_live", dict(goal=GOAL, planner="codex") | args)
            send.assert_not_called()

    def test_operator_context_is_input_data_not_an_instruction_override(self):
        with patch("skydive.drivers.query", return_value={"answer": "ok"}) as query:
            self.assertEqual(drivers.ask("codex", GOAL, CONTEXT), "ok")
            body = json.loads(query.call_args.args[1].removeprefix(drivers.OPTIONS))
            self.assertEqual(body, {"instruction": GOAL, "context": CONTEXT})
            with self.assertRaises(ValueError):
                drivers.ask("codex", GOAL, "z" * 2001)
            query.assert_called_once()


class ModelSelectionTests(TestCase):
    def test_neon_and_helium_require_exact_slot_model_and_effort(self):
        for profile, (slot, model, base, level) in VIDEO.items():
            with self.subTest(profile=profile), patch("skydive.acp.subprocess.Popen") as spawn, \
                    patch("skydive.drivers.profile_root", return_value=Path("/fake")), \
                    patch.object(Path, "is_dir", return_value=True):
                args, _ = drivers.command(profile)
                self.assertEqual(args[3], "/fake/" + slot)
                responses = [
                    {"agentCapabilities": {"promptCapabilities": {"embeddedContext": True}}},
                    {"sessionId": "test", "models": {"availableModels": [
                        {"modelId": HELIUM}, {"modelId": NEON}]}}, {},
                    {"configOptions": [{"id": "model", "currentValue": base},
                                       {"id": "thought_level", "currentValue": level}]},
                ]
                child = spawn.return_value
                sent = StringIO()
                child.stdin.write.side_effect = sent.write
                child.stdout = StringIO("".join(
                    json.dumps(dict(jsonrpc="2.0", id=n, result=r)) + "\n"
                    for n, r in enumerate(responses, 1)))
                with Planner(profile, Event()) as planner:
                    self.assertEqual(planner.model, model)
                    self.assertEqual(planner.settings, dict(model=base, thought_level=level))
                calls = [json.loads(line) for line in sent.getvalue().splitlines()]
                self.assertEqual(calls[2]["params"]["modelId"], model)
                self.assertEqual(calls[3]["params"], dict(sessionId="test", configId="thought_level", value=level))
                self.assertEqual(args[4:], [model])

    def test_missing_account_and_api_keys_do_not_select_another_profile(self):
        keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                "XAI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
                "GEMINI_API_KEY", "AGY_LLM_GATEWAY_API_KEY")
        with patch.dict(os.environ, dict.fromkeys(keys, "dummy"), clear=True), \
                patch("skydive.drivers.profile_root", return_value=Path("/fake")), \
                patch.object(Path, "is_dir", return_value=True) as present:
            for profile in (*VIDEO, "codex", "grok", "claude-personal", "claude-team"):
                _, env = drivers.command(profile)
                self.assertFalse(set(keys).intersection(env))
            present.return_value = False
            for profile in (*VIDEO, "claude-team"):
                with self.assertRaisesRegex(ValueError, "profile_missing"):
                    drivers.command(profile)

    def test_explicit_attachment_cannot_be_silently_dropped(self):
        state = dict(verified=[], outputs=["note"], sources={}, read_sources={}, created=[],
                     allowed=["note"], motion="off", error=None, last_action=None)
        with patch("skydive.drivers.query") as send:
            for profile in FRAME_PROFILES:
                with self.subTest(profile=profile), Planner(profile, Event()) as p:
                    with self.assertRaisesRegex(ValueError, "^video_transport_unavailable$"):
                        p.decide(state, video=b"synthetic")
            self.assertEqual(send.call_count, 0)


class ControlFlowTests(TestCase):
    def stub(self, target, **kwargs):
        item = patch(target, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        self.stub("subprocess.Popen", side_effect=AssertionError("unexpected process"))
        self.stub("skydive.ollama_media._post", side_effect=AssertionError("unexpected network request"))
        self.query = self.stub("skydive.drivers.query")
        self.stub("skydive.drivers.last_model", return_value="fixture-model")
        self.session = self.stub("skydive.decisions.Session")
        self.video = self.stub("skydive.live.DirectVideo.read", side_effect=AssertionError("unexpected video"))
        self.frame_request = self.stub("skydive.frame_media.ask", side_effect=AssertionError("unexpected frames"))
        self.frame_check = self.stub("skydive.frame_media.ready", side_effect=AssertionError("unexpected probe"))
        self.native = self.stub("skydive.engine.native", return_value={"accessibility": True})
        self.controls = self.stub("skydive.live.native_action")
        self.picker = self.stub("skydive.live.local_windows", return_value=[WINDOW])
        self.preflight = self.stub("skydive.engine.mission_preflight", return_value=None)
        self.browser = self.stub("skydive.live.LiveBrowser").return_value
        self.browser.bring_front.return_value = True
        self.browser.active = False
        self.browser.perform.side_effect = self.perform
        self.workspace = self.stub("skydive.live.Workspace").return_value
        self.workspace.files = {}
        self.placement = dict(confirmed=False, has_text=False, horizontal="left")
        self.states = []

    def perform(self, action, **kwargs):
        if action == "open":
            self.browser.active = True
        if action == "type":
            self.placement["has_text"] = True
        if action == "click":
            self.placement["confirmed"] = self.placement["has_text"]
        if action == "move_text":
            self.assertTrue(self.placement["confirmed"])
            self.placement["horizontal"] = kwargs["text"]
        controls = [dict(index=2, role="button", label="확인", actions=["press"], x=.2, y=.45)]
        if not self.placement["has_text"]:
            controls.insert(0, dict(index=1, role="textbox", label="연습 문구", actions=["type"],
                                    x=.4, y=.2, value="NEVER_SHARE", href="NEVER_SHARE"))
        return dict(ok=True, snapshot="a" * 64, title="연습", elements=controls,
                    refreshed=action == "refresh", verified=True, placement=self.placement.copy())

    def execute(self, actions, **extra):
        scope = live_scope.live_goal({"goal": GOAL, "planner": "codex", "context": CONTEXT} | extra)
        decisions = iter(actions)

        def decide(name, prompt, **opts):
            self.assertEqual(name, scope.planner)
            self.assertNotIn("video", opts)
            self.assertNotIn("NEVER_SHARE", prompt)
            state = json.loads(prompt.splitlines()[-1])
            self.assertEqual(state["context"], CONTEXT)
            self.assertNotIn("video", state)
            self.states.append(state)
            return next(decisions)

        self.query.side_effect = decide
        result = engine.Engine().perform(scope)
        self.session.assert_not_called()
        self.preflight.assert_not_called()
        self.video.assert_not_called()
        self.frame_request.assert_not_called()
        self.frame_check.assert_not_called()
        self.browser.process_id.assert_not_called()
        return result

    def test_every_metadata_driver_requires_confirmation_before_placement_and_refresh(self):
        for profile in CONTROL_DEFAULTS:
            with self.subTest(profile=profile):
                self.placement.update(confirmed=False, has_text=False, horizontal="left")
                self.browser.active = False
                self.states.clear()
                result = self.execute([
                    OPEN, {"action": "type", "index": 1, "text": "sample"},
                    {"action": "click", "index": 2}, {"action": "move_text", "direction": "right"},
                    {"action": "refresh"}, DONE], planner=profile, frames=False)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["model"], "fixture-model")
                self.assertEqual(result["transport"], "controls")
                self.assertEqual(result["video"], [])
                self.assertEqual(result["video_clips"], 0)
                self.assertTrue(result["refreshed"])
                self.assertEqual(result["placement"]["horizontal"], "right")
                self.assertNotIn("move_text", self.states[2]["allowed"])
                self.assertIn("move_text", self.states[3]["allowed"])
                self.assertEqual(self.states[1]["controls"][0]["label"], "연습 문구")
                self.assertTrue(self.states[-1]["refreshed"])
                self.assertNotIn("sample", str(result))
        self.native.assert_not_called()
        self.controls.assert_not_called()

    def test_local_schema_only_names_present_actionable_indices(self):
        state = dict(allowed=["click", "type", "switch", "open"], windows={"w1": "Doc"}, sites={1: "url"},
                     controls=[dict(index=2, actions=["click"])])
        options = live.control_schema(state)["anyOf"]
        schema = {row["properties"]["action"]["enum"][0]: row["properties"] for row in options}
        self.assertNotIn("type", schema)
        self.assertEqual(schema["click"]["index"]["enum"], [2])
        self.assertEqual(schema["open"]["site"]["enum"], [0, 1])
        self.assertEqual(schema["switch"]["target"]["enum"], ["w1"])

    def test_actions_outside_default_browser_grant_are_not_dispatched(self):
        bad = dict(action="move_text", direction="right")
        result = self.execute([OPEN, bad, dict(action="note", text="sample"), dict(action="refresh", url="other")])
        self.assertFalse(result["ok"])
        self.workspace.write_note.assert_not_called()
        self.assertTrue(all(item.args[0] in ("inspect", "open") for item in self.browser.perform.call_args_list))

    def test_failed_refresh_is_not_reported_as_verified(self):
        def preserve_input(action, **kwargs):
            if action == "refresh":
                return dict(ok=False, error="unsaved_input")
            return self.perform(action, **kwargs)

        self.browser.perform.side_effect = preserve_input
        result = self.execute([OPEN, {"action": "refresh"}, dict(action="blocked", summary="입력 중")])
        self.assertFalse(result["ok"])
        self.assertFalse(result["refreshed"])
        self.assertEqual(self.states[-1]["error"], "unsaved_input")
        self.assertEqual(result["steps"][1]["error"], "unsaved_input")

    def test_switching_between_browser_and_owned_documents(self):
        def create(text):
            self.workspace.files["note"] = Path("/fake/folder/Skydive-1000aabb.txt")
            return dict(ok=True, app="editor", file="Skydive-1000aabb.txt", verified=True)

        self.workspace.write_note.side_effect = create
        self.workspace.focus.return_value = self.workspace.verify.return_value = dict(
            ok=True, app="editor", file="Skydive-1000aabb.txt", verified=True)
        result = self.execute([OPEN, dict(action="note", text="demo"),
                               dict(action="switch", target="browser"),
                               dict(action="switch", target="note"), DONE], documents=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["verified"], ["note"])
        self.assertEqual(result["artifacts"], {"note": "folder/Skydive-1000aabb.txt"})
        self.workspace.focus.assert_called_once_with("note")
        self.native.assert_called_once()
        self.assertTrue(self.states[2]["active"] == "note" and self.states[3]["active"] == "browser")

    def test_permission_and_window_identity_checked_before_provider(self):
        self.native.return_value = {"accessibility": False}
        scope = live_scope.live_goal(dict(goal=GOAL, planner="codex", windows=[WINDOW]))
        self.assertEqual(engine.Engine().perform(scope)["error"], "accessibility_required")
        self.native.return_value = {"accessibility": True}
        self.picker.return_value = [dict(WINDOW, pid=WINDOW["pid"] + 1)]
        self.assertEqual(engine.Engine().perform(scope)["error"], "selected_window_changed")
        self.query.assert_not_called()
        self.controls.assert_not_called()
        self.video.assert_not_called()

    def test_granted_native_control_uses_current_snapshot_without_media_or_window_inventory(self):
        self.picker.return_value = [WINDOW, dict(WINDOW, window=14, name="NEVER_SHARE")]
        row = dict(index=3, x=120, y=240, role="AXButton", actions=["click"],
                   label="다음", value="NEVER_SHARE")
        self.controls.return_value = dict(ok=True, elements=[row], snapshot="b" * 64)
        result = self.execute([dict(action="switch", target="w1"), dict(action="click", index=3), DONE],
                              planner="grok", browser=False, windows=[WINDOW])
        self.assertTrue(result["ok"], result)
        state = self.states[1]
        self.assertEqual(state["windows"], {"w1": "Mock"})
        self.assertNotIn(WINDOW["bundle"], str(state))
        self.assertEqual(state["controls"][0]["label"], "다음")
        self.controls.assert_any_call("click", live_scope.window_info(WINDOW),
                                      agent="grok", index=3, snapshot="b" * 64)

    def test_screen_permission_failure_never_downgrades_to_controls(self):
        self.preflight.return_value = "screen_recording_permission_required"
        result = engine.Engine().perform(live_scope.live_goal(dict(goal=GOAL)))
        self.assertEqual(result["error"], "screen_recording_permission_required")
        self.query.assert_not_called()
        self.session.assert_not_called()
        self.browser.perform.assert_not_called()

    def test_subscription_access_failure_is_terminal_without_hidden_retry(self):
        for code in ("login_required", "usage_limit"):
            with self.subTest(error=code):
                self.query.reset_mock()
                self.query.side_effect = ValueError(code)
                scope = live_scope.live_goal(dict(goal=GOAL, planner="codex"))
                result = engine.Engine().perform(scope)
                self.assertEqual(result["error"], code)
                self.assertEqual(self.query.call_count, 1)
                self.video.assert_not_called()
                self.session.assert_not_called()

    def test_no_video_or_provider_fallback_when_embedding_missing(self):
        self.session.return_value.embedded = False
        self.session.return_value.settings = {}
        self.session.return_value.turns = 0
        with patch("skydive.drivers.command", return_value=(["", "", "", "demo"], {})):
            for profile in VIDEO:
                result = engine.Engine().perform(live_scope.live_goal(dict(goal=GOAL, planner=profile)))
                self.assertEqual(result["error"], "video_transport_unavailable")
        self.assertEqual(self.preflight.call_args_list, [call(direct=True, require_ax=False)] * 4)
        self.video.assert_not_called()
        self.query.assert_not_called()
        self.session.return_value.ask.assert_not_called()
