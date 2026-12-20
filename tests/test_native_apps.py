"""Process ownership and real-app planning contracts. Synthetic objects only."""

from dataclasses import replace
import json
from threading import Condition, Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import live, native_apps as native
from skydive.live_scope import Window, live_goal
from skydive.steering import Steering


AGENT = "claude-team"
CUE = "MuJoCo를 관찰하고 내가 '다음 장면'이라고 말하면 속도를 낮춰."
ROWS = [dict(t=0.0, x=-2.0, y=0.0, z=1.0), dict(t=1.3, x=-1.0, y=2.0, z=0.2)]


def binding(n):
    return Window(pid=200 + n, window=300 + n, bundle=f"org.example.app{n}", name=f"Example {n}")


def plan(*moves, **changes):
    return json.dumps(dict(dict(moves=list(moves), next="observe", reply=""), **changes))


class ParserTests(TestCase):
    def test_only_user_names_not_url_components(self):
        self.assertFalse(native.request_native("https://example.org/mujoco/foxglove"))
        self.assertTrue(native.request_native("MuJoCo에서 확인해 줘"))
        self.assertEqual(
            set(native.named("Gazebo와 MuJoCo, https://example.org/foxglove")),
            {"gazebo", "mujoco", "browser"},
        )

    def test_choices_can_narrow_the_explicit_target_but_do_not_decide_its_direction(self):
        opts = ["gazebo.play", "mujoco.top", "mujoco.faster", "mujoco.slower"]
        goal = "Gazebo와 MuJoCo를 봐. 음성은 무조코 배속을 뜻해."
        for utterance in ("올려", "더", "낮게", "천천히"):
            self.assertEqual(native.scoped_choices(goal, [utterance], opts), opts[2:])
        self.assertEqual(native.scoped_choices(goal, ["가제보 상황을 다시 봐"], opts), ["gazebo.play"])
        self.assertEqual(native.scoped_choices("새로 살펴봐", ["변경"], opts), opts)
        self.assertEqual(native.scoped_choices(goal, ["브라우저 스크롤"], opts), [])

    def test_only_explicit_single_spoken_controls(self):
        for phrase, action in (
            ("Please refresh the browser", "browser.refresh"),
            ("Refresh. Browser.", "browser.refresh"),
            ("브라우저에서 아래로 스크롤해 주세요", "browser.down"),
            ("가제보를 일시정지 해줘", "gazebo.pause"),
            ("무조코 속도를 낮춰 주세요", "mujoco.slower"),
            ("Foxglove go forward", "foxglove.forward"),
        ):
            self.assertEqual(native.spoken_command(phrase), action)
        for phrase in ("move forward", "don't refresh the browser", "pause browser",
                       "refresh browser and send", "please refresh the browser?",
                       "브라우저에서 아래로 스크롤하지 마", "refresh browser, refresh browser"):
            self.assertIsNone(native.spoken_command(phrase))

    def test_elliptical_speech_requires_a_single_owner_assignment_and_capability(self):
        modes = ["mujoco.slower", "mujoco.faster", "gazebo.play", "mujoco.play", "mujoco.side"]
        check = native.assigned_speech
        goal = "여러 창을 확인해. 음성 지시는 MuJoCo 속도에 적용해."
        self.assertEqual(check(goal, ["조금 더 빠르게 해 줘"], modes), "mujoco.faster")
        self.assertEqual(check(goal, ["slow down please"], modes), "mujoco.slower")
        self.assertEqual(check("음성은 Gazebo 재생 상태에 적용해", ["지금 시작하다"], modes), "gazebo.play")
        self.assertEqual(check("음성은 MuJoCo 시점에 적용해", ["옆에서 보여 줘"], modes), "mujoco.side")
        for value in ("speed up?", "속도 올리지 마", "위에서 보여", "시작해",
                      "더 빠르게 해줘 그리고 멈춰", "잠깐 기다려", "Move forward"):
            self.assertIsNone(check(goal, [value], modes))
        for value in ("MuJoCo 속도", "음성은 MuJoCo와 Gazebo 속도", "음성은 MuJoCo 속도와 카메라",
                      goal + " 음성 지시는 취소.", goal + " 조작하지 마", "영상을 보고 판단해"):
            self.assertIsNone(check(value, ["move faster"], modes))
        self.assertIsNone(check(goal, ["다음은 다른 앱에 지시", "가속"], modes))
        self.assertIsNone(check(goal, ["가속"], ["mujoco.slower"]))

    def test_single_voice_adjustment_is_not_reversed_in_later_observations(self):
        cameras = {"mujoco.side", "mujoco.top", "mujoco.back"}
        controls = cameras | {"browser.back", "gazebo.pause", "gazebo.play"}
        check = native.single_adjustment
        self.assertEqual(check("", ["Switch camera view."], controls), cameras)
        self.assertEqual(check("", ["카메라 시점을 바꿔 줘"], controls), cameras)
        self.assertFalse(check("", ["switch camera view twice"], controls))
        self.assertEqual(check("음성은 Gazebo 재생 상태에 적용해", ["지금 시작하다"], controls),
                         {"gazebo.play", "gazebo.pause"})
        self.assertFalse(check("", ["view each angle"], controls))

    def test_conflicting_speed_requests_are_rejected_in_both_orders(self):
        for first, second in (("mujoco.faster", "mujoco.slower"), ("mujoco.slower", "mujoco.faster")):
            with self.assertRaisesRegex(ValueError, "conflicting_speed"):
                native.parse(plan(first, second), [first, second], [])

    def test_more_pixels_only_for_named_authorized_text_area(self):
        self.assertEqual(
            native.reading_panel("가제보와 브라우저를 봐. 가제보의 제목을 알려 줘.", native.APPS), "gazebo"
        )
        self.assertEqual(
            native.reading_panel("브라우저와 뮤조코로 작업해. 사이트 이름을 읽어 줘.", native.APPS),
            "browser",
        )
        self.assertIsNone(native.reading_panel("사이트 이름을 읽어 줘.", ("mujoco",)))
        self.assertIsNone(native.reading_panel("가제보와 무조코 텍스트를 함께 읽어 줘.", native.APPS))
        self.assertIsNone(native.reading_panel("무조코에서 움직임을 관찰해 줘.", native.APPS))

    def test_cue_is_short_literal_and_unambiguous(self):
        self.assertEqual(native.cue_from(CUE), "다음 장면")
        self.assertEqual(native.normalized("  다음 장면! "), native.normalized("다음장면"))
        for text in (
            "MuJoCo를 확인",
            "음성으로 말할게",
            "문서에 '다음'을 써 줘",
            "내가 '다음'이나 '이전'이라고 말하면",
            "when I say 'one/two'",
        ):
            with self.subTest(text=text):
                self.assertEqual(native.cue_from(text), "")

    def test_end_watch_commands_are_never_eligible_for_a_binding(self):
        for phrase in ("관찰 종료", "연속 관찰 종료", "관찰 끝", "End Watch"):
            with self.subTest(phrase=phrase):
                self.assertEqual(native.cue_from(CUE.replace("다음 장면", phrase)), "")

    def test_plan_rejects_external_or_unbound_operators_duplicate_keys_and_unsafe_text(self):
        allowed = ["mujoco.side", "mujoco.pause", "mujoco.reset"]
        valid = plan("mujoco.side")
        self.assertEqual(native.parse(f"```json\n{valid}\n```", allowed, [])["moves"], ["mujoco.side"])
        for raw in [
            None,
            "{}",
            "[]",
            "not json",
            valid + valid,
            "x" * 6401,
            '{"moves":[],"moves":[],"next":"done","reply":"x"}',
            plan("shell.open"),
            plan("gazebo.pause"),
            plan("mujoco.side", "mujoco.side"),
            plan("mujoco.side", next="blocked"),
            plan("mujoco.side", next="retry"),
            plan("mujoco.side", command="unsafe"),
            plan(reply="bad\x00reply"),
            plan(reply=42),
            plan(moves="mujoco.side"),
            plan(moves=[None]),
            plan(on_cue="mujoco.pause"),
        ]:
            with self.subTest(raw=str(raw)[:60]), self.assertRaises(ValueError):
                native.parse(raw, allowed, [])
        for raw in [plan(), plan(on_cue="mujoco.reset"), plan(on_cue="gazebo.pause")]:
            with self.assertRaises(ValueError):
                native.parse(raw, allowed, ["mujoco.pause"])
        too_many = [f"mujoco.action{i}" for i in range(native.MAX_MOVES + 1)]
        with self.assertRaises(ValueError):
            native.parse(plan(*too_many), too_many, [])

    def test_receipt_requires_explicit_success_and_redacts_diagnostics(self):
        for payload in [None, {"ok": 1}, {"ok": False, "error": "/private/details"}]:
            with self.assertRaisesRegex(ValueError, "^native_unverified$"):
                native.checked(payload)


class OfflineTests(TestCase):
    def stub(self, name, **kwargs):
        obj = patch(name, **kwargs)
        self.addCleanup(obj.stop)
        return obj.start()

    def setUp(self):
        for name in (
            "subprocess.Popen",
            "socket.socket.connect",
            "socket.getaddrinfo",
            "skydive.drivers.query",
            "skydive.drivers.run_cli",
            "skydive.decisions.Session",
        ):
            self.stub(name, side_effect=AssertionError(f"unexpected external operation {name}"))
        self.focus = self.stub("skydive.native_apps.native_action", return_value={"ok": True})
        self.picker = self.stub("skydive.native_apps.local_windows", return_value=[])
        self.stub("skydive.native_apps.sleep")
        self.browser = Mock(active=False)
        self.browser.process_id.return_value = 91
        self.browser.bring_front.return_value = True
        self.apps = native.RealApps(self.browser)
        self.devices = {}
        for index, key in enumerate(["gazebo", "mujoco", "foxglove"], 1):
            app = self.devices[key] = Mock(root_pid=100 + index)
            app.window.return_value = binding(index)
            app.actions = ("play", "pause", "slower", "faster", "top", "side", "back", "reset")
            app.start.return_value = app.focus.return_value = {"ok": True}
            app.action.side_effect = lambda op, *, agent=None: {"ok": True, "action": op}
            app.status.return_value = dict(ok=True, time=0.0, paused=True)
            app.telemetry.return_value = ROWS
            app.samples.return_value = ROWS
        self.launch = self.stub("skydive.native_apps._live_process", side_effect=self.devices.__getitem__)
        self.mj = self.devices["mujoco"]
        self.fox = self.devices["foxglove"]
        self.gz = self.devices["gazebo"]
        self.guard = Mock()

    def prepare(self, *names):
        self.apps.prepare(names, AGENT, self.guard)


class RealAppsTests(OfflineTests):
    def test_exact_child_binding_before_and_after_focus(self):
        self.prepare("mujoco")
        feeds = Mock()
        self.apps.attach(feeds, "mujoco")
        feeds.attach.assert_called_once_with("mujoco", window=binding(2), child_root=self.mj.root_pid)
        self.mj.focus.side_effect = lambda: self.mj.window.configure_mock(return_value=binding(9)) or {
            "ok": True
        }
        with self.assertRaisesRegex(ValueError, "selected_window_changed"):
            self.apps.perform("mujoco.top", AGENT, self.guard)
        self.mj.action.assert_not_called()
        self.focus.assert_not_called()

    def test_no_unowned_browser_or_ambiguous_window(self):
        self.browser.active = True
        foreign = dict(pid=99, window=20, name="Other", bundle="org.example.Other")
        owned = dict(foreign, pid=91)
        for candidates in ([foreign], [owned, dict(owned, window=21)]):
            self.picker.return_value = candidates
            with self.assertRaises(ValueError):
                self.prepare("browser")
        self.picker.return_value = [owned, foreign]
        self.prepare("browser")
        feeds = Mock()
        self.apps.attach(feeds, "browser")
        feeds.attach.assert_called_once_with("browser", browser_pid=91)
        self.browser.process_id.return_value = 0
        with self.assertRaises(ValueError):
            self.apps.perform("browser.down", AGENT, self.guard)
        self.focus.assert_not_called()

    def test_preparation_failure_closes_only_new_instance_and_cleanup_is_idempotent(self):
        self.prepare("gazebo")
        self.mj.start.return_value = {"ok": False, "error": "startup_failed"}
        with self.assertRaisesRegex(ValueError, "startup_failed"):
            self.prepare("gazebo", "mujoco")
        self.mj.close.assert_called_once()
        self.gz.close.assert_not_called()
        self.assertNotIn("mujoco", self.apps.bindings)
        self.apps.close()
        self.apps.close()
        self.gz.close.assert_called_once()
        self.browser.close.assert_not_called()
        with self.assertRaisesRegex(ValueError, "missing_window"):
            self.apps.window("gazebo")
        with self.assertRaisesRegex(ValueError, "invalid_native_scope"):
            self.prepare("gazebo")

    def test_missing_telemetry_never_supplies_a_default_trajectory(self):
        with self.assertRaisesRegex(ValueError, "recording_not_ready"):
            self.prepare("foxglove")
        self.fox.start.assert_not_called()
        self.mj.telemetry.return_value = []
        self.mj.status.return_value = dict(ok=True, time=0.1, paused=False)
        with self.assertRaisesRegex(ValueError, "recording_not_ready"):
            self.prepare("mujoco", "foxglove")
        self.mj.action.assert_not_called()
        self.fox.start.assert_not_called()

    def test_measure_initially_paused_viewer_then_forward_actual_clock_and_positions(self):
        self.mj.telemetry.side_effect = [ROWS[:1], ROWS]
        self.prepare("mujoco", "foxglove")
        self.assertEqual(self.mj.action.call_args_list, [call("play"), call("pause")])
        self.assertEqual(self.fox.start.call_args.kwargs["samples"], ROWS)
        self.assertEqual(self.apps.recorded_from, "mujoco")

    def test_previous_session_engine_does_not_replace_the_requested_source(self):
        self.prepare("gazebo", "foxglove")
        self.assertEqual(self.apps.recorded_from, "gazebo")
        self.prepare("mujoco", "foxglove")
        self.assertEqual(self.apps.recorded_from, "mujoco")
        self.assertEqual(self.fox.start.call_args.kwargs["samples"], ROWS)
        self.fox.close.assert_called_once()
        self.gz.samples.assert_called_once()

    def test_observation_only_preserves_existing_player_and_browser(self):
        self.prepare("gazebo", "foxglove", "mujoco")
        with self.assertRaisesRegex(ValueError, "observation_only"):
            self.apps.prepare(("mujoco", "foxglove"), AGENT, self.guard, read_only=True)
        self.fox.close.assert_not_called()
        self.fox.start.assert_called_once()
        self.assertEqual(self.apps.recorded_from, "gazebo")
        self.browser.active = True
        self.browser.bound_page.return_value = "https://numpy.org/"
        with self.assertRaisesRegex(ValueError, "observation_only"):
            self.apps.prepare(
                ("browser",), AGENT, self.guard, url="https://www.python.org/", read_only=True
            )
        self.browser.navigate_public.assert_not_called()

    def test_interrupted_measurement_pauses_and_does_not_open_player(self):
        def guard():
            if self.mj.action.called:
                raise ValueError("cancelled")

        self.guard.side_effect = guard
        self.mj.telemetry.return_value = ROWS[:1]
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.prepare("mujoco", "foxglove")
        self.assertEqual(self.mj.action.call_args_list, [call("play"), call("pause")])
        self.fox.start.assert_not_called()

    def test_gazebo_maps_real_yz_and_playback_requires_visual_confirmation(self):
        self.prepare("gazebo", "foxglove")
        self.assertEqual(
            self.fox.start.call_args.kwargs["samples"],
            [dict(t=r["t"], x=r["y"], z=r["z"]) for r in ROWS],
        )
        self.assertEqual(self.apps.recorded_from, "gazebo")
        for wrong in [
            dict(action="pause", progress_verified=True, trajectory_visible=True),
            dict(action="play", progress_verified=False, trajectory_visible=True),
            dict(action="play", progress_verified=True, trajectory_visible=False),
        ]:
            self.fox.action.side_effect = None
            self.fox.action.return_value = dict(ok=True, **wrong)
            with self.assertRaises(ValueError):
                self.apps.perform("foxglove.play", AGENT, self.guard)
        with self.assertRaisesRegex(ValueError, "action_outside_scope"):
            self.apps.perform("foxglove.close", AGENT, self.guard)

    def test_player_focus_and_click_follow_the_current_actor(self):
        self.prepare("gazebo", "foxglove")
        self.assertEqual(self.fox.start.call_args.kwargs["agent"], AGENT)
        for agent in ("gemini-helium-xhigh-2", "claude-team"):
            self.apps.perform("foxglove.forward", agent, self.guard)
            self.focus.assert_called_with("focus", binding(3), agent=agent)
            self.fox.action.assert_called_with("forward", agent=agent)


class NativeOperatorTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.feeds = self.stub("skydive.native_apps.LiveFeeds").return_value
        self.feeds.sources = {}

        def attach(key, **kwargs):
            self.feeds.sources[key] = SimpleNamespace(
                changed=Condition(), done=Event(), count=6, error=None
            )

        self.feeds.attach.side_effect = attach
        self.clip = object()
        self.feeds.take.return_value = self.clip, dict(frames=3, fps=6)
        self.ask = self.stub("skydive.native_apps.frame_media.ask")
        self.stop = Event()
        self.control = Steering(self.stop)
        scope = live_goal(dict(goal=CUE, planner=AGENT, frames=True))
        self.run_state = live.LiveRun(
            scope,
            SimpleNamespace(stopped=self.stop, steering=self.control),
            Mock(),
            automatic=SimpleNamespace(revoked=Event()),
        )
        self.op = self.run_state.native = native.NativeOperator(self.apps, self.run_state)
        self.op.start(self.run_state)
        self.addCleanup(self.op.close)
        self.addCleanup(self.apps.close)
        self.planner_start = Mock()
        self.advance()

    def advance(self, speech=None):
        if speech is not None:
            self.control.speaking()
            self.assertEqual(self.control.submit(speech, voice=True), "accepted")
        run = self.run_state
        run.turn = self.control.begin(run.deadline)
        run.step += 1
        run.revise()

    def select(self):
        return self.run_state.next_action(self.planner_start)

    def commit(self, command):
        self.assertTrue(self.control.commit(self.run_state.turn))
        self.run_state.act(command)

    def test_model_selects_reversible_binding_only_after_owner_request(self):
        self.ask.return_value = (
            plan("mujoco.side", "mujoco.back", on_cue="mujoco.slower"),
            "fixture-v1",
        )
        first = self.select()
        self.assertEqual(first["action"], "mujoco.side")
        args, opts = self.ask.call_args
        self.assertIs(args[2], self.clip)
        self.assertIn("다음 장면", args[1])
        self.assertIn("mujoco.slower", opts["schema"]["properties"]["on_cue"]["enum"])
        self.assertNotIn("mujoco.reset", opts["schema"]["properties"]["on_cue"]["enum"])
        self.commit(first)
        self.mj.action.assert_called_once_with("side")
        self.assertIsNone(self.op.armed(self.run_state))
        self.advance("다음 장면!")
        followup = self.select()
        self.assertEqual(followup["action"], "mujoco.slower")
        self.assertEqual(self.run_state.origin, "voice_binding")
        self.commit(followup)
        self.assertEqual(self.mj.action.call_args_list, [call("side"), call("slower")])
        self.assertFalse(self.run_state.pending)
        self.assertEqual(self.op.metrics()["voice_bindings"], 1)
        self.assertIsNone(self.op.armed(self.run_state))
        self.ask.assert_called_once()

    def test_wrong_phrase_replans_instead_of_executing_an_obsolete_queue(self):
        self.ask.side_effect = [
            (plan("mujoco.side", "mujoco.top", on_cue="mujoco.slower"), "fixture-v1"),
            (plan("mujoco.back"), "fixture-v1"),
        ]
        self.commit(self.select())
        self.advance("방향을 바꿔 주세요")
        self.commit(self.select())
        self.assertEqual(self.mj.action.call_args_list, [call("side"), call("back")])
        self.assertIn("방향을 바꿔 주세요", self.ask.call_args.args[1])
        self.assertEqual(self.ask.call_count, 2)
        self.assertIsNone(self.op.cue)

    def test_expired_cue_is_not_dispatched(self):
        self.ask.return_value = plan("mujoco.side", on_cue="mujoco.slower"), "fixture-v1"
        self.commit(self.select())
        self.op.cue_time -= 1000
        self.advance("다음 장면")
        self.assertIsNone(self.op.armed(self.run_state))
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_called_once_with("side")

    def test_typed_phrase_cannot_trigger_a_voice_only_binding(self):
        self.ask.return_value = plan("mujoco.side", on_cue="mujoco.slower"), "fixture-v1"
        self.commit(self.select())
        self.assertEqual(self.control.submit("다음 장면"), "accepted")
        self.advance()
        self.assertIsNone(self.op.armed(self.run_state))
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_called_once_with("side")

    def test_model_cannot_invent_a_cue_from_context(self):
        self.run_state.scope = replace(self.run_state.scope, goal="MuJoCo를 봐 주세요", context=CUE)
        self.run_state.user_goal = self.run_state.scope.goal
        self.ask.return_value = plan("mujoco.side", on_cue="mujoco.slower"), "fixture-v1"
        with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
            self.select()
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_not_called()

    def test_rejected_over_budget_plan_cannot_install_a_binding(self):
        self.run_state.step = self.run_state.scope.limit
        self.ask.return_value = (
            plan("mujoco.side", "mujoco.top", on_cue="mujoco.slower"),
            "fixture-v1",
        )
        with self.assertRaisesRegex(ValueError, "step_limit"):
            self.select()
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_not_called()

    def test_blocked_plan_never_installs_a_cue(self):
        self.ask.return_value = (
            plan(next="blocked", reply="중단", on_cue="mujoco.slower"),
            "fixture-v1",
        )
        self.assertEqual(self.select()["action"], "blocked")
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_not_called()

    def test_changed_window_cannot_inherit_a_cue(self):
        self.ask.return_value = plan("mujoco.side", on_cue="mujoco.slower"), "fixture-v1"
        self.commit(self.select())
        self.advance("다음 장면")
        self.mj.window.return_value = binding(99)
        with self.assertRaisesRegex(ValueError, "selected_window_changed"):
            self.op.armed(self.run_state)
        self.assertIsNone(self.op.cue)

    def test_cue_cannot_be_executed_prematurely(self):
        self.ask.return_value = plan("mujoco.slower", on_cue="mujoco.slower"), "fixture-v1"
        with self.assertRaisesRegex(ValueError, "premature_cue"):
            self.select()
        self.mj.action.assert_not_called()
        self.assertIsNone(self.op.cue)

    def test_continuous_observations_do_not_extend_or_replace_a_binding(self):
        self.op.continuous = True
        self.ask.side_effect = [
            (plan(on_cue="mujoco.slower"), "fixture"),
            (plan(reply="계속 관찰 중"), "fixture"),
        ]
        with patch("skydive.native_apps.monotonic", return_value=100) as clock:
            self.commit(self.select())
            self.assertEqual(self.control.cue_until, 140)
            clock.return_value = 135
            self.advance()
            self.commit(self.select())
            schema = self.ask.call_args.kwargs["schema"]["properties"]
            self.assertNotIn("on_cue", schema)
            self.assertNotIn("mujoco.slower", schema["moves"]["items"]["enum"])
            self.assertEqual(self.control.cue_move, "mujoco.slower")
            self.assertEqual(self.control.cue_until, 140)
            clock.return_value = 141
            self.advance("다음 장면")
            self.assertIsNone(self.op.armed(self.run_state))
        self.mj.action.assert_not_called()

    def test_later_model_response_cannot_execute_the_reserved_action_without_speech(self):
        self.op.continuous = True
        self.ask.side_effect = [
            (plan(on_cue="mujoco.slower"), "fixture"),
            (plan("mujoco.slower"), "fixture"),
        ]
        self.commit(self.select())
        self.advance()
        with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
            self.select()
        with self.assertRaisesRegex(ValueError, "action_outside_scope"):
            self.op.act(self.run_state, "mujoco.slower")
        self.mj.action.assert_not_called()

    def test_superseded_visual_decision_cannot_arm_or_act(self):
        def interrupt(*args, **kwargs):
            self.control.speaking()
            return plan("mujoco.top", on_cue="mujoco.slower"), "fixture-v1"

        self.ask.side_effect = interrupt
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.select()
        self.assertIsNone(self.op.cue)
        self.mj.action.assert_not_called()
        self.assertFalse(self.control.commit(self.run_state.turn))

    def test_correction_during_focus_stops_before_physics_effect(self):
        self.ask.return_value = plan("mujoco.top", on_cue="none"), "fixture-v1"
        cmd = self.select()
        self.mj.focus.side_effect = lambda: self.control.speaking() or {"ok": True}
        with self.assertRaisesRegex(live.Fault, "interrupted"):
            self.commit(cmd)
        self.mj.action.assert_not_called()
        self.assertFalse(self.op.metrics()["verified_moves"])

    def test_correction_during_post_focus_identity_check_stops_spoken_action(self):
        self.advance("무조코 감속")
        cmd = self.select()

        def current_window():
            if self.mj.focus.called:
                self.assertEqual(self.control.submit("이제 관찰만 해 줘"), "accepted")
            return binding(2)

        self.mj.window.side_effect = current_window
        with self.assertRaisesRegex(live.Fault, "interrupted"):
            self.commit(cmd)
        self.mj.focus.assert_called_once()
        self.mj.action.assert_not_called()
        self.assertFalse(self.op.metrics()["verified_moves"])

    def test_global_stop_and_revocation_prevent_effects(self):
        self.stop.set()
        with self.assertRaisesRegex(live.Fault, "cancelled"):
            self.op.act(self.run_state, "mujoco.play")
        self.stop.clear()
        self.run_state.automatic.revoked.set()
        with self.assertRaisesRegex(live.Fault, "cancelled"):
            self.op.act(self.run_state, "mujoco.play")
        self.mj.focus.assert_not_called()
        self.mj.action.assert_not_called()

    def test_wait_for_spoken_binding_interrupts_a_finish_without_an_extra_inference(self):
        from threading import Thread

        self.control.local_microphone(True)
        self.ask.return_value = plan("mujoco.top", next="done", on_cue="mujoco.slower"), "fixture-v1"
        self.commit(self.select())
        self.advance()
        arrived = Event()

        def speech():
            arrived.wait(1)
            self.control.speaking()
            self.control.submit("다음 장면", voice=True)

        worker = Thread(target=speech)
        worker.start()
        arrived.set()
        with self.assertRaisesRegex(live.Fault, "interrupted"):
            self.select()
        worker.join(1)
        self.assertFalse(worker.is_alive())
        self.advance()
        self.assertEqual(self.select()["action"], "mujoco.slower")
        self.ask.assert_called_once()

    def test_binding_only_plan_waits_before_its_first_finish(self):
        self.control.local_microphone(True)
        self.ask.return_value = (
            plan(next="done", reply="신호를 기다립니다.", on_cue="mujoco.slower"),
            "fixture",
        )

        def speak_during_wait(timeout):
            self.assertGreater(timeout, 0)
            self.assertEqual(self.control.cue_label, "다음 장면")
            self.control.speaking()
            self.assertEqual(self.control.submit("다음 장면", voice=True), "accepted")

        with patch.object(self.control.changed, "wait", side_effect=speak_during_wait) as wait:
            with self.assertRaisesRegex(live.Fault, "interrupted"):
                self.select()
        wait.assert_called_once()
        self.mj.action.assert_not_called()
        self.advance()
        self.commit(self.select())
        self.assertEqual(self.run_state.origin, "voice_binding")
        self.mj.action.assert_called_once_with("slower")
        self.ask.assert_called_once()
        self.assertFalse(self.run_state.pending)

    def test_cue_is_not_kept_after_a_malformed_replacement_plan(self):
        self.ask.side_effect = [
            (plan("mujoco.top", on_cue="mujoco.slower"), "fixture-v1"),
            ("{}", "fixture-v1"),
        ]
        self.commit(self.select())
        self.advance()
        with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
            self.select()
        self.assertIsNone(self.op.cue)

    def test_voice_binding_single_use_does_not_repeat_during_replan(self):
        self.ask.side_effect = [
            (plan("mujoco.top", on_cue="mujoco.slower"), "fixture"),
            (plan("mujoco.top", next="done", reply="확인했어요"), "fixture"),
        ]
        self.commit(self.select())
        self.advance("다음 장면")
        self.commit(self.select())
        self.assertEqual(self.run_state.origin, "voice_binding")
        self.advance()
        self.select()
        offered = self.ask.call_args.kwargs["schema"]["properties"]["moves"]["items"]["enum"]
        self.assertNotIn("mujoco.slower", offered)
        with self.assertRaisesRegex(ValueError, "action_outside_scope"):
            self.op.act(self.run_state, "mujoco.slower")
        self.assertEqual(self.mj.action.call_args_list, [call("top"), call("slower")])

    def test_direct_spoken_command_requires_authorized_target_and_exact_utterance(self):
        self.assertIsNone(native.spoken_command("속도 낮춰"))
        self.assertIsNone(native.spoken_command("무조코 감속하지 마"))
        self.assertIsNone(native.spoken_command("무조코 감속하고 창 닫아"))
        self.assertIsNone(native.spoken_command("무조코 초기화"))
        self.assertEqual(native.spoken_command("가제보 한 단계 진행해 줘!"), "gazebo.step")
        self.advance("가제보 일시 정지")
        self.assertIsNone(self.op.direct_speech(self.run_state))
        self.advance("무조코 감속해 줘")
        self.commit(self.select())
        self.assertEqual(self.run_state.origin, "direct_speech")
        self.ask.assert_not_called()
        self.mj.action.assert_called_once_with("slower")
        self.advance()
        self.assertIsNone(self.op.direct_speech(self.run_state))

    def test_watch_without_controls_never_arms_a_cue(self):
        self.op.read_only = True
        self.assertFalse(self.op.controls())
        self.advance("무조코 감속")
        self.assertIsNone(self.op.direct_speech(self.run_state))
        self.mj.action.assert_not_called()

    def test_watch_only_correction_cancels_queue_binding_and_future_direct_commands(self):
        self.ask.side_effect = [
            (plan("mujoco.side", "mujoco.top", on_cue="mujoco.slower"), "fixture"),
            (plan(), "fixture"),
            (plan(), "fixture"),
        ]
        self.commit(self.select())
        self.assertTrue(self.run_state.pending)
        self.assertTrue(self.control.cue_label)
        self.advance("이제 조작하지 말고 관찰만 해 줘")
        self.commit(self.select())
        self.assertFalse(self.run_state.pending)
        self.assertFalse(self.control.cue_label)
        self.assertIsNone(self.op.cue)
        self.advance("무조코 감속")
        self.commit(self.select())
        self.assertEqual(self.ask.call_count, 3)
        for request in self.ask.call_args_list[1:]:
            props = request.kwargs["schema"]["properties"]
            self.assertNotIn("on_cue", props)
            self.assertEqual(props["moves"]["maxItems"], 0)
        with self.assertRaisesRegex(ValueError, "action_outside_scope"):
            self.op.act(self.run_state, "mujoco.slower")
        self.mj.action.assert_called_once_with("side")

    def test_replacement_recording_verified_before_releasing_prior_player(self):
        self.prepare("gazebo", "foxglove")
        new = Mock()
        new.window.return_value = binding(14)
        new.start.return_value = {"ok": True}
        self.launch.side_effect = None
        self.launch.return_value = new
        self.apps.reload_recording("gazebo", self.guard, agent=AGENT)
        self.assertIs(self.apps.apps["foxglove"], new)
        self.assertEqual(self.apps.bindings["foxglove"], binding(14))
        self.fox.close.assert_called_once()
        new.start.assert_called_once_with(
            samples=[dict(t=row["t"], x=row["y"], z=row["z"]) for row in ROWS],
            before_effect=self.guard,
            agent=AGENT,
        )

    def test_failed_replacement_leaves_the_previous_player_available(self):
        self.prepare("gazebo", "foxglove")
        new = Mock()
        new.start.side_effect = ValueError("player_error")
        self.launch.side_effect = None
        self.launch.return_value = new
        with self.assertRaisesRegex(ValueError, "player_error"):
            self.apps.reload_recording("mujoco", self.guard, agent=AGENT)
        self.assertIs(self.apps.apps["foxglove"], self.fox)
        self.assertEqual(self.apps.recorded_from, "gazebo")
        self.fox.close.assert_not_called()
        new.close.assert_called_once()

    def test_priority_choice_is_from_current_model_and_uses_same_live_video(self):
        self.run_state.agent = native.frame_media.LOCAL
        self.advance("방향을 바꿔")
        self.ask.side_effect = [
            (json.dumps({"command": "mujoco.faster"}), "local"),
            (plan("mujoco.top"), "local"),
        ]
        self.commit(self.select())
        name, prompt, clip, token = self.ask.call_args.args
        self.assertEqual(name, self.run_state.agent)
        self.assertIs(clip, self.clip)
        self.assertIs(token, self.run_state.turn)
        self.assertIn("방향을 바꿔", prompt)
        self.mj.action.assert_called_once_with("faster")
        self.assertEqual(self.run_state.origin, "native_video")
        self.advance()
        self.assertEqual(self.select()["action"], "mujoco.top")
        props = self.ask.call_args.kwargs["schema"]["properties"]
        self.assertNotIn("command", props)
        self.assertFalse(native.SPEED_CONTROLS.intersection(props["moves"]["items"]["enum"]))
        self.assertEqual(self.feeds.take.call_count, 2)

    def test_camera_correction_is_not_repeated_in_later_video_steps(self):
        run = self.run_state
        run.agent = native.frame_media.LOCAL
        run.scope = replace(run.scope, goal="MuJoCo 확인. 음성은 MuJoCo 카메라 시점에 적용해.")
        self.advance("Switch, camera view!")
        self.ask.side_effect = [
            (json.dumps({"command":"mujoco.side"}), "local"),
            (plan("mujoco.top"), "local"),
            (json.dumps({"command":"mujoco.top"}), "local"),
        ]
        self.commit(self.select())
        self.advance()
        with self.assertRaisesRegex(ValueError,"invalid_native_plan"):
            self.select()
        offered=self.ask.call_args.kwargs["schema"]["properties"]["moves"]["items"]["enum"]
        self.assertFalse({"mujoco.side","mujoco.top","mujoco.back"}.intersection(offered))
        self.advance("카메라를 다시 바꿔")
        self.commit(self.select())
        self.assertEqual(self.mj.action.call_args_list,[call("side"),call("top")])

    def test_priority_reads_actual_frames_and_rejects_unsupported_target(self):
        self.run_state.agent = native.frame_media.MUSE
        self.advance("달라진 장면")
        with patch(
            "skydive.muse_media.perceive", return_value=('{"command":"gazebo.play"}', "local", {})
        ) as predict:
            with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
                self.select()
        self.assertFalse(predict.call_args.kwargs["detail"])
        self.assertIs(predict.call_args.args[1], self.clip)
        self.mj.action.assert_not_called()

    def test_local_cue_has_distinct_observation_step_and_no_early_command(self):
        self.run_state.agent = native.frame_media.LOCAL
        self.ask.side_effect = [('{"command":"mujoco.slower"}', "local"), (plan("mujoco.top"), "local")]
        command = self.select()
        self.assertEqual(command["action"], "observe")
        self.commit(command)
        self.advance()
        command = self.select()
        self.assertEqual(command["action"], "mujoco.top")
        props = self.ask.call_args.kwargs["schema"]["properties"]
        self.assertFalse(native.SPEED_CONTROLS.intersection(props["moves"]["items"]["enum"]))
        self.mj.action.assert_not_called()
        self.advance("다음 장면")
        self.commit(self.select())
        self.mj.action.assert_called_once_with("slower")

    def test_stopped_stream_prevents_action_even_after_visual_decision(self):
        self.ask.return_value = plan("mujoco.top", on_cue="none"), "demo"
        cmd = self.select()
        self.feeds.sources["mujoco"].done.set()
        with self.assertRaisesRegex(ValueError, "window_unavailable"):
            self.commit(cmd)
        self.mj.action.assert_not_called()

    def test_already_completed_batch_is_not_replayed_to_write_a_final_answer(self):
        self.ask.side_effect = [
            (plan("mujoco.side", "mujoco.play", on_cue="none"), "local"),
            (plan("mujoco.side", "mujoco.play", on_cue="none", next="done", reply="완료"), "local"),
        ]
        self.commit(self.select())
        self.advance()
        self.commit(self.select())
        self.advance()
        self.assertEqual(self.select()["action"], "finish")
        self.assertEqual(self.mj.action.call_args_list, [call("side"), call("play")])

    def test_visible_text_is_output_only_and_survives_a_change_of_view(self):
        self.run_state.agent = native.frame_media.LOCAL
        self.run_state.scope = replace(self.run_state.scope, goal="MuJoCo 창의 이름을 알려줘.")
        self.run_state.user_goal = self.run_state.scope.goal
        self.feeds.sources["gazebo"] = SimpleNamespace(
            changed=Condition(), done=Event(), count=9, error=None
        )
        self.apps.apps["gazebo"] = self.gz
        self.apps.bindings["gazebo"] = self.gz.window()
        self.feeds.take.return_value = (self.clip, dict(frames=2, fps=6, detail_view="mujoco"))
        self.ask.side_effect = [
            (plan("mujoco.side", visible_text="mujoco.reset"), "qwen"),
            (plan(next="done", reply="확인", visible_text=""), "qwen"),
        ]
        self.commit(self.select())
        self.advance()
        finish = self.select()
        self.assertEqual(finish["action"], "finish")
        self.assertIn("mujoco.reset", finish["summary"])
        self.assertNotIn("화면에서 읽은 문구", self.ask.call_args.args[1])
        self.mj.action.assert_called_once_with("side")
        self.op.close()
        self.assertIsNone(self.op.reading)

    def test_visible_text_rejects_unexpected_structured_content(self):
        for value in (None, [], "a" * 97, "a\nb", "a\x00b"):
            with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
                native.parse(plan(visible_text=value), [], [], with_reading=True)
        with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
            native.parse(plan(visible_text="extra"), [], [])

    def test_small_profile_gets_choice_of_unvisited_apps_and_preserves_new_owner_authority(self):
        self.run_state.agent = native.frame_media.LOCAL
        goal = "Gazebo, MuJoCo, Foxglove 각 앱을 조작해 줘."
        self.run_state.scope = replace(self.run_state.scope, goal=goal)
        self.run_state.user_goal = goal
        self.ask.side_effect = [
            ('{"command":"mujoco.side","next":"observe","reply":""}', "local"),
            ('{"command":"gazebo.pause","next":"observe","reply":""}', "local"),
            ('{"command":"mujoco.play"}', "local"),
        ]
        self.commit(self.select())
        self.advance()
        self.commit(self.select())
        offered = self.ask.call_args.kwargs["schema"]["properties"]["command"]["enum"]
        self.assertEqual({m.split(".")[0] for m in offered if "." in m}, {"gazebo", "foxglove"})
        self.assertTrue({"blocked", "observe"}.issubset(offered))
        self.advance("무조코를 다시 움직이게 해 줘")
        self.assertEqual(self.select()["action"], "mujoco.play")
        self.assertIn("mujoco.play", self.ask.call_args.kwargs["schema"]["properties"]["command"]["enum"])

    def test_small_profile_can_decline_and_cannot_supply_unavailable_command(self):
        self.run_state.agent = native.frame_media.LOCAL
        goal = "Gazebo와 MuJoCo 각 앱을 조작해 줘."
        self.run_state.scope = replace(self.run_state.scope, goal=goal)
        self.run_state.user_goal = goal
        self.ask.side_effect = [
            ('{"command":"browser.open","next":"observe","reply":""}', "local"),
            ('{"command":"blocked","next":"done","reply":"불가"}', "local"),
        ]
        with self.assertRaisesRegex(ValueError, "invalid_native_plan"):
            self.select()
        self.advance()
        self.assertEqual(self.select()["action"], "blocked")
        self.mj.action.assert_not_called()
        self.gz.action.assert_not_called()

    def test_last_unvisited_target_is_enlarged_without_prescribing_a_command(self):
        self.run_state.agent = native.frame_media.LOCAL
        self.feeds.sources.clear()
        self.op.scope = ()
        goal = "Gazebo와 MuJoCo 각 앱을 조작해 줘."
        self.run_state.scope = replace(self.run_state.scope, goal=goal)
        self.run_state.user_goal = goal
        self.ask.side_effect = [
            ('{"command":"mujoco.side","next":"observe","reply":""}', "local"),
            ('{"command":"observe","next":"observe","reply":"확인 중"}', "local"),
        ]
        self.commit(self.select())
        self.advance()
        self.assertEqual(self.select()["action"], "observe")
        self.assertEqual(self.feeds.take.call_args.kwargs["focus"], "gazebo")
        self.gz.action.assert_not_called()
