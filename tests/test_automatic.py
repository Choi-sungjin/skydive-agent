"""In-memory tests of the local desktop grant. No real windows, network or model calls."""
from dataclasses import asdict, replace
import json
import subprocess
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import agent, automatic as auto, engine, frame_media, live
from skydive.commands import Plan
from skydive.live_scope import Window, live_goal


CALC = Window(21, 31, "com.apple.calculator", "Calculator")
EDITOR = Window(22, 32, "com.apple.TextEdit", "TextEdit")
BROWSER = Window(23, 33, "com.google.Chrome", "Chrome")
TOKEN = "a1" * 16
OPENED = dict(ok=True, window=asdict(CALC), created=True, close_token=TOKEN)
SITE = "https://www.python.org/about/"
GOAL = "현재 창을 확인하고 계산기로 128+37을 계산하세요."
LAUNCH = dict(action="launch", app="calculator")
CALCULATE = dict(action="calculate", expression="128+37")
NAVIGATE = dict(action="navigate", url=SITE)
DONE = dict(action="finish", summary="완료")


class HelperTests(TestCase):
    def test_restricted_transport_and_invalid_responses(self):
        with patch("skydive.automatic.subprocess.run") as send:
            send.return_value = subprocess.CompletedProcess([], 0, json.dumps(OPENED).encode())
            self.assertEqual(auto.current_window(), CALC)
            self.assertEqual(send.call_args.args[0], [auto.HOST])
            params = send.call_args.kwargs
            self.assertEqual(json.loads(params["input"]), {"action": "current"})
            self.assertEqual(set(params["env"]), {"PATH", "HOME"})
            self.assertEqual(params["stderr"], subprocess.DEVNULL)
            for failure in (subprocess.CompletedProcess([], 1, b'{"ok":true}'),
                            subprocess.CompletedProcess([], 0, b'{"ok":false,"ok":true}'),
                            subprocess.CompletedProcess([], 0, b'{"ok":"true"}'),
                            subprocess.TimeoutExpired("mock", 1), OSError("mock")):
                send.side_effect = [failure]
                self.assertIsNone(auto.current_window())

    def test_fixed_app_ids_and_matching_receipt_only(self):
        with patch.object(auto, "helper") as send:
            for app in ([], None, "finder", "preview", "terminal", "/tmp/app", "com.apple.calculator", SITE):
                with self.subTest(app=app), self.assertRaisesRegex(ValueError, "app_not_allowed"):
                    auto.open_application(app)
            send.assert_not_called()
            for invalid in (dict(OPENED, ok=False), dict(OPENED, window=asdict(EDITOR)),
                            dict(OPENED, window=dict(asdict(CALC), pid=1)), dict(OPENED, created=False),
                            dict(OPENED, created=1), dict(OPENED, close_token="invalid")):
                send.return_value = invalid
                with self.assertRaises(ValueError):
                    auto.open_application("calculator")
            send.return_value = dict(ok=True, created=False, window=asdict(CALC))
            self.assertEqual(auto.open_application("calculator")[0], CALC)
            self.assertEqual(send.call_args, call(action="open", app="calculator"))

    def test_cleanup_is_bound_to_new_window_and_requires_positive_confirmation(self):
        with patch.object(auto, "helper") as send:
            for invalid in (None, {}, dict(OPENED, ok=False), dict(OPENED, created=False),
                            dict(OPENED, created=1), dict(OPENED, close_token=None),
                            dict(OPENED, close_token=TOKEN + "\n"), dict(OPENED, window={}),
                            dict(OPENED, window=asdict(EDITOR))):
                self.assertFalse(auto.close_test_window("calculator", invalid))
            self.assertFalse(auto.close_test_window("chess", OPENED))
            self.assertFalse(auto.close_test_window("editor", OPENED))
            send.assert_not_called()
            send.side_effect = [dict(ok=False, closed=True), dict(ok=True, closed=False),
                                dict(ok=True, closed=True)]
            self.assertFalse(auto.close_test_window("calculator", OPENED))
            self.assertFalse(auto.close_test_window("calculator", OPENED))
            self.assertTrue(auto.close_test_window("calculator", OPENED))
            self.assertEqual(send.call_args, call(action="close", app="calculator",
                                                   close_token=TOKEN, **CALC.binding()))


class GrantTests(TestCase):
    def test_named_app_is_available_only_from_explicit_user_text(self):
        self.assertIn("lmstudio",auto.launchable("LM Studio에서 확인"))
        self.assertNotIn("lmstudio",auto.launchable("사이트를 봐 줘"))
        self.assertNotIn("chrome",auto.launchable("https://chrome.example.org/"))
        self.assertNotIn("notes",auto.launchable("새 메모를 만들어 줘"))
        self.assertIn("notes",auto.launchable("메모 앱을 열어 줘"))
        self.assertNotIn("terminal",auto.launchable("Terminal.app"))
        with self.assertRaisesRegex(ValueError,"app_not_allowed"):
            auto.open_application("vscode",user_goal="홈페이지")

    def test_different_foreground_after_submit_aborts_before_capture(self):
        session=auto.DesktopSession("codex")
        with patch.object(auto,"current_window",side_effect=[EDITOR,CALC]):
            session.pin()
            with self.assertRaisesRegex(ValueError,"foreground_changed"):
                session.enter(session.prepare("대상 확인"))
        self.assertIsNone(session.browser)

    def test_only_visual_profiles_and_unchanged_scopes_are_accepted(self):
        for profile in ("local", "ollama", "unknown", "", None):
            with self.assertRaisesRegex(ValueError, "invalid_auto_profile"):
                auto.DesktopSession(profile)
        for profile in auto.AVAILABLE:
            session = auto.DesktopSession(profile)
            scope = session.prepare(GOAL)
            self.assertEqual(scope.frames, profile in frame_media.PROFILES)
            self.assertTrue(scope.documents and scope.browser)
            self.assertFalse(scope.sites or scope.windows)
            self.assertIsNone(session.check(scope))
            for change in (dict(planner="other"), dict(frames=not scope.frames),
                           dict(sites=(SITE,)), dict(windows=(EDITOR,)), dict(start_on_target=True),
                           dict(browser=False), dict(documents=False), dict(read_only=True)):
                with self.assertRaisesRegex(ValueError, "invalid_auto_grant"):
                    session.check(replace(scope, **change))
            session.close()
            with self.assertRaisesRegex(ValueError, "invalid_auto_grant"):
                session.check(scope)
            with self.assertRaisesRegex(ValueError, "cancelled"):
                session.prepare(GOAL)

    def test_serialized_live_scope_carries_no_desktop_authority(self):
        owner = auto.DesktopSession("codex")
        scope = owner.prepare(GOAL)
        self.assertNotIn("automatic", scope.wire())
        with patch("skydive.agent.request") as send:
            for field in ("automatic", "desktop", "launch", "navigate", "close_token"):
                with self.assertRaises(ValueError):
                    agent.call("skydive_live", {"goal": GOAL, field: True})
                with self.assertRaises(ValueError):
                    live_goal(dict(scope.wire(), **{field: True}))
            send.assert_not_called()
        desktop = engine.Engine()
        self.assertEqual(desktop.perform(scope, automatic=True)["error"], "invalid_auto_grant")
        self.assertEqual(desktop.perform(Plan("calculator", "open"), automatic=owner)["error"],
                         "invalid_auto_grant")
        with patch("skydive.live.LiveBrowser") as browser, patch("skydive.automatic.open_application") as launch:
            run = live.LiveRun(live_goal(scope.wire()), desktop, lambda _: None)
            for decision in (LAUNCH, CALCULATE, NAVIGATE):
                self.assertNotIn(decision["action"], run.allowed())
                with self.assertRaisesRegex(live.Fault, "action_outside_scope"):
                    run.act(decision)
            browser.return_value.navigate_public.assert_not_called()
            launch.assert_not_called()

    def test_only_recent_successful_context_survives_within_the_session(self):
        session = auto.DesktopSession("codex")
        for index in range(5):
            session.remember(SimpleNamespace(answer=f"reply {index}", error=None,
                                            user_goal=f"prompt {index}", windows={"w1": EDITOR}))
        session.remember(SimpleNamespace(answer="discard", error="cancelled"))
        self.assertEqual([v["answer"] for v in session.previous], ["reply 2", "reply 3", "reply 4"])
        self.assertEqual(session.past_windows, [EDITOR])
        session.close()
        self.assertFalse(session.previous or session.past_windows)

    def test_duplicate_bindings_do_not_consume_slots(self):
        state = SimpleNamespace(windows={})
        self.assertEqual(auto.DesktopSession.add(state, CALC), "w1")
        self.assertEqual(auto.DesktopSession.add(state, CALC), "w1")
        for i in range(2, 7):
            auto.DesktopSession.add(state, replace(EDITOR, window=i))
        with self.assertRaisesRegex(ValueError, "window_limit"):
            auto.DesktopSession.add(state, EDITOR)


class AutomaticRunTests(TestCase):
    def stub(self, target, **kwargs):
        item = patch(target, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        self.stub("subprocess.Popen", side_effect=AssertionError("no external process"))
        self.stub("socket.getaddrinfo", side_effect=AssertionError("no network"))
        self.stub("skydive.frame_media.ready", return_value=None)
        self.stub("skydive.engine.native", return_value=dict(ok=True, accessibility=True))
        self.stub("skydive.live.local_windows", side_effect=AssertionError("no window inventory"))
        self.stub("skydive.live.Workspace", side_effect=AssertionError("no file creation"))
        self.foreground = EDITOR
        self.current = self.stub("skydive.automatic.current_window", side_effect=lambda: self.foreground)
        self.helper = self.stub("skydive.automatic.helper", side_effect=self.launch)
        self.native = self.stub("skydive.live.native_action", return_value=dict(
            ok=True, elements=[], snapshot="b" * 64, title="not-for-model"))
        self.window_factory = self.stub("skydive.automatic.LiveBrowser")
        self.browser = self.window_factory.return_value
        self.browser.active = False
        self.browser.bring_front.return_value = True
        self.browser.process_id.return_value = BROWSER.pid
        self.browser.navigate_public.side_effect = self.navigate
        self.browser.perform.return_value = dict(ok=True, elements=[], title="not-for-model")
        self.vision = self.stub("skydive.live.DirectVideo").return_value
        self.vision.stream = None
        self.vision.metadata = None
        self.vision.clips = self.vision.frames = self.vision.dropped_frames = 0
        self.vision.read.side_effect = self.capture
        self.model = self.stub("skydive.frame_media.ask", side_effect=self.respond)
        self.owner = auto.DesktopSession("codex")
        self.addCleanup(self.owner.close)
        self.desktop = engine.Engine()
        self.desktop.calculate = Mock(return_value=dict(ok=True, display="165"))
        self.states = []
        self.inputs = []

    def launch(self, *, action, app):
        self.assertEqual((action, app), ("open", "calculator"))
        self.foreground = CALC
        return OPENED.copy()

    def navigate(self, url, *, agent):
        self.assertEqual((url, agent), (SITE, "codex"))
        self.browser.active = True
        self.foreground = BROWSER
        return dict(ok=True, url=url)

    def capture(self, app, **selector):
        self.vision.metadata = {"app": app, "fps": 2, "frames": 4}
        self.vision.clips += 1
        self.vision.frames += 4
        return b"fixture:" + app.encode()

    def respond(self, name, prompt, clip, stopped, **_):
        self.assertEqual(name, "codex")
        self.assertNotIn(TOKEN, prompt)
        self.assertNotIn("not-for-model", prompt)
        self.states.append(json.loads(prompt.splitlines()[-1]))
        self.inputs.append(clip)
        decision = next(self.actions)
        if callable(decision):
            decision = decision()
        return json.dumps(decision), "gpt-test"

    def execute(self, *actions):
        self.actions = iter(actions)
        return self.desktop.perform(self.owner.prepare(GOAL), automatic=self.owner)

    def test_current_window_is_observed_before_first_decision(self):
        result = self.execute(DONE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.inputs, [b"fixture:w1"])
        self.assertEqual(self.states[0]["active"], "w1")
        self.assertEqual(self.states[0]["windows"], {"w1": EDITOR.name})
        self.assertIn("launch", self.states[0]["allowed"])
        self.assertNotIn("calculate", self.states[0]["allowed"])
        self.vision.read.assert_called_once_with("w1", window=EDITOR)
        self.native.assert_called_once_with("inspect", EDITOR, agent="codex")
        self.window_factory.assert_called_once_with((), auto_navigation=True)

    def test_protected_window_does_not_select_unrelated_fallback(self):
        self.foreground = None
        result = self.execute(DONE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.inputs, [None])
        self.assertEqual(self.states[0]["windows"], {})
        self.assertIsNone(self.states[0]["active"])
        self.vision.read.assert_not_called()
        self.native.assert_not_called()

    def test_fresh_app_then_navigation_uses_actual_bound_target_and_hides_token(self):
        self.foreground = None
        result = self.execute(LAUNCH, CALCULATE, NAVIGATE, DONE)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.inputs, [None, b"fixture:w1", b"fixture:w1", b"fixture:browser"])
        self.assertIn("calculate", self.states[1]["allowed"])
        self.assertNotIn("calculate", self.states[-1]["allowed"])
        self.helper.assert_called_once_with(action="open", app="calculator")
        self.desktop.calculate.assert_called_once_with("128+37",expected_window=CALC)
        self.browser.navigate_public.assert_called_once_with(SITE, agent="codex")
        self.vision.read.assert_called_with("browser", pid=BROWSER.pid)
        self.assertNotIn(TOKEN, str(result))
        self.browser.close.assert_not_called()

    def test_existing_owned_browser_is_recognized_and_reused_until_revoked(self):
        self.foreground = BROWSER
        self.browser.active = True
        self.owner.browser = self.browser
        for _ in range(2):
            self.assertTrue(self.execute(DONE)["ok"])
        self.assertEqual(self.inputs, [b"fixture:browser"] * 2)
        self.vision.read.assert_called_with("browser", pid=BROWSER.pid)
        self.window_factory.assert_not_called()
        self.owner.close()
        self.browser.close.assert_called_once()

    def test_foreground_change_during_capture_discards_media_before_model(self):
        self.current.side_effect = [EDITOR, EDITOR, replace(EDITOR, window=88)]
        result = self.execute()
        self.assertEqual(result["error"], "foreground_changed")
        self.vision.read.assert_called_once_with("w1", window=EDITOR)
        self.model.assert_not_called()
        self.native.assert_not_called()

    def test_foreground_change_during_inference_prevents_dispatch(self):
        def change():
            self.foreground = replace(EDITOR, pid=444)
            return dict(action="click", index=1)
        result = self.execute(change)
        self.assertEqual(result["error"], "foreground_changed")
        self.assertEqual([c.args[0] for c in self.native.call_args_list], ["inspect"])
        self.assertEqual(self.owner.previous, [])

    def test_revoke_during_inference_prevents_launch(self):
        def invalidate():
            self.owner.revoked.set()
            return LAUNCH
        self.assertEqual(self.execute(invalidate)["error"], "cancelled")
        self.helper.assert_not_called()

    def test_unapproved_routes_input_and_arbitrary_app_are_rejected(self):
        result = self.execute(dict(action="navigate", url="https://127.0.0.1/"),
                              dict(action="launch", app="/Applications/Custom.app"),
                              dict(action="type", index=1, text="secret token"))
        self.assertFalse(result["ok"])
        self.helper.assert_not_called()
        self.browser.navigate_public.assert_not_called()
        self.assertTrue(all(c.args[0] == "inspect" for c in self.native.call_args_list))

    def test_expressions_must_be_simple_even_on_calculator(self):
        self.foreground = CALC
        result = self.execute(*(dict(action="calculate", expression=s) for s in ("1+2+3", "1.0/2", "3+4;")))
        self.assertFalse(result["ok"])
        self.desktop.calculate.assert_not_called()
