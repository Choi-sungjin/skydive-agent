"""Exercise the automatic grant through Engine → LiveRun → NativeOperator.

Only the application, capture and provider boundaries are fakes. No app,
video source, transport, native helper or model is started.
"""

from dataclasses import asdict, replace
import json
from threading import Condition, Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import automatic, engine, frame_media, live, native_apps
from skydive.live_scope import Window, live_goal
from skydive.steering import Steering


OTHER = Window(65, 820, "example.Unrelated", "외부 창")
GOAL = "현재 Gazebo Sim 창을 보고 진자를 일시 정지해 줘."


def decision(*moves, reply="확인했습니다.", next_step="done"):
    return dict(moves=list(moves), next=next_step, reply=reply)


class NativeRoutingTests(TestCase):
    def stub(self, target, **kwargs):
        item = patch(target, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        deny = AssertionError("unexpected desktop, network or provider call")
        for target in (
            "subprocess.Popen",
            "socket.getaddrinfo",
            "socket.socket.connect",
            "skydive.automatic.helper",
            "skydive.live.native_action",
            "skydive.live.local_windows",
            "skydive.live.Workspace",
            "skydive.live.LiveBrowser",
            "skydive.drivers.query",
            "skydive.native_apps.local_windows",
            "skydive.sim_control.PhysicsWindow",
        ):
            self.stub(target, side_effect=deny)
        self.stub("skydive.engine.native", return_value=dict(ok=True, accessibility=True))
        self.stub("skydive.frame_media.ready", return_value=None)
        self.frontmost = self.stub("skydive.automatic.current_window", return_value=OTHER)
        self.stub("skydive.native_apps.RealApps.current", return_value=None)
        self.timeline = self.stub("skydive.live_feeds.LiveFeeds.enable_timeline")
        self.preview = self.stub("skydive.live_feeds.LiveFeeds.start_preview")
        self.browser = self.stub("skydive.automatic.LiveBrowser").return_value
        self.browser.active = False
        self.direct = self.stub("skydive.live.DirectVideo").return_value
        self.direct.stream = self.direct.metadata = None
        self.direct.clips = self.direct.frames = self.direct.dropped_frames = 0
        self.direct.read.side_effect = deny
        self.desktop = engine.Engine()
        self.control = self.desktop.steering = Steering(self.desktop.stopped)
        self.owner = automatic.DesktopSession("grok")
        self.addCleanup(self.owner.close)
        self.apps = {}
        for i, key in enumerate(("gazebo", "mujoco", "foxglove")):
            win = Window(100 + i, 200 + i, "example." + key, key)
            app = self.apps[key] = Mock(root_pid=win.pid, actions=("play", "pause", "reset"))
            app.start.return_value = app.focus.return_value = dict(ok=True)
            app.window.return_value = win
            app.action.side_effect = lambda name, *, agent=None: dict(
                ok=True, action=name, progress_verified=True, trajectory_visible=True
            )
        self.apps["gazebo"].samples = [
            dict(t=0.1, x=0.25, y=0.7, z=1.0),
            dict(t=1.2, x=0.25, y=-0.2, z=1.1),
        ]
        self.factory = self.stub("skydive.native_apps._live_process", side_effect=self.apps.__getitem__)
        self.focus = self.stub("skydive.native_apps.native_action", return_value=dict(ok=True))
        self.streams, self.selectors, self.requests = {}, {}, []
        self.stub("skydive.live_feeds.WindowVideo", side_effect=self.stream)
        self.stub("skydive.live_feeds.LiveFeeds.take", autospec=True, side_effect=self.capture)
        self.ask = self.stub("skydive.frame_media.ask", side_effect=self.predict)
        self.events = []

    def stream(self, key, **selector):
        self.selectors[key] = selector
        stream = self.streams[key] = Mock(changed=Condition(), done=Event(), count=4, received=3)
        return stream

    def capture(self, feeds, token, *, sequence, count, **kwargs):
        self.assertTrue(sequence)
        self.assertFalse(token.is_set())
        keys = tuple(feeds.sources)
        self.assertTrue(keys)
        return keys, dict(app="native", fps=6, frames=count, realtime=True, windows=list(keys))

    def predict(self, name, prompt, clip, token, **kwargs):
        self.assertEqual(name, self.owner.profile)
        self.assertNotIn(OTHER.name, prompt)
        self.assertNotIn(OTHER.bundle, prompt)
        self.requests.append((clip, json.loads(prompt.splitlines()[-1])))
        action = next(self.answers)
        if callable(action):
            action = action(token)
        return json.dumps(action, ensure_ascii=False), "vision-test"

    def execute(self, *answers, goal=GOAL, progress=None):
        self.answers = iter(answers)
        self.owner.pin()
        return self.desktop.perform(
            self.owner.prepare(goal), automatic=self.owner, progress=progress or self.events.append
        )

    def browser_fixture(self):
        owned = Window(190, 290, "com.google.Chrome", "Browser")
        self.browser.process_id.return_value = owned.pid
        self.stub("skydive.native_apps.local_windows", return_value=[asdict(OTHER), asdict(owned)])

        def navigate(url, *, agent):
            self.browser.active = True
            self.browser.bound_page.return_value = url
            return dict(ok=True)

        self.browser.navigate_public.side_effect = navigate
        return owned

    def test_default_binds_own_app_and_never_uses_unrelated_foreground(self):
        self.owner.past_windows = [OTHER]
        reply = self.execute(decision("gazebo.pause"))
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.requests[0][0], ("gazebo",))
        self.assertEqual(
            set(self.requests[0][1]["available"]), {"gazebo.pause", "gazebo.play", "gazebo.reset"}
        )
        self.assertEqual(reply["native"]["apps"], ["gazebo"])
        self.assertEqual(reply["native"]["frames_received"], {"gazebo": 3})
        self.assertEqual(reply["native"]["frame_slots"], {"gazebo": 4})
        self.assertEqual(reply["verified"], ["gazebo.pause"])
        self.assertEqual([s["action"] for s in reply["steps"]], ["gazebo.pause", "finish"])
        self.assertEqual(reply["video_clips"], 1)
        self.assertEqual(reply["model"], "vision-test")
        self.assertEqual(reply["transport"], frame_media.TRANSPORT)
        self.assertTrue(self.control.closed)
        self.assertIsNone(self.owner.lab)
        self.direct.read.assert_not_called()
        self.factory.assert_called_once_with("gazebo")
        app = self.apps["gazebo"]
        self.assertEqual(self.selectors["gazebo"]["window"], app.window.return_value)
        self.assertEqual(self.selectors["gazebo"]["child_root"], app.root_pid)
        self.streams["gazebo"].close.assert_called_once()
        app.focus.assert_called_once()
        app.action.assert_called_once_with("pause")
        app.close.assert_not_called()
        self.owner.close()
        app.close.assert_called_once()

    def test_all_apps_use_owned_windows_and_foxglove_uses_measured_poses(self):
        result = self.execute(
            decision("foxglove.play", "mujoco.reset", "gazebo.pause"),
            goal="MuJoCo, 가제보, Foxglove 각 앱을 한 번씩 조작해 줘.",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.requests[0][0], ("gazebo", "mujoco", "foxglove"))
        self.assertEqual(self.factory.call_args_list, [call(k) for k in self.apps])
        self.assertEqual(
            self.apps["foxglove"].start.call_args.kwargs["samples"],
            [dict(t=0.1, x=0.7, z=1.0), dict(t=1.2, x=-0.2, z=1.1)],
        )
        self.assertEqual(self.owner.real_apps.recorded_from, "gazebo")
        self.assertEqual(
            [m["move"] for m in result["native"]["verified_moves"]],
            ["foxglove.play", "mujoco.reset", "gazebo.pause"],
        )
        self.focus.assert_called_once_with("focus", self.apps["foxglove"].window.return_value, agent="grok")
        self.assertEqual(self.apps["foxglove"].start.call_args.kwargs["agent"], self.owner.profile)
        self.apps["foxglove"].action.assert_called_once_with("play", agent=self.owner.profile)

    def test_unavailable_app_does_not_substitute_lab_or_other_window(self):
        self.apps["mujoco"].start.side_effect = ValueError("mujoco_unavailable")
        result = self.execute(goal="실제 MuJoCo를 보여 줘.")
        self.assertEqual(result["error"], "mujoco_unavailable")
        self.factory.assert_called_once_with("mujoco")
        self.apps["mujoco"].close.assert_called_once()
        self.assertFalse(self.streams or self.owner.previous or self.owner.lab)
        self.direct.read.assert_not_called()
        self.ask.assert_not_called()

    def test_interruption_while_starting_never_launches_next_app_or_retries(self):
        def interrupt(*, before_effect):
            self.assertIsNotNone(self.control.turn)
            self.assertEqual(self.control.submit("다음 앱은 열지 마세요."), "accepted")
            before_effect()
            self.fail("obsolete startup reached the next effect")

        self.apps["gazebo"].start.side_effect = interrupt
        result = self.execute(goal="Gazebo와 MuJoCo를 열어 줘.")
        self.assertEqual(result["error"], "interrupted")
        self.factory.assert_called_once_with("gazebo")
        self.apps["gazebo"].close.assert_called_once()
        self.assertFalse(self.owner.real_apps.apps or self.streams)
        self.ask.assert_not_called()

    def test_partial_start_failure_closes_only_newly_owned_instances(self):
        pool = self.owner.real_apps = native_apps.RealApps(self.browser)
        old = pool.apps["gazebo"] = self.apps["gazebo"]
        pool.bindings["gazebo"] = old.window()
        self.apps["foxglove"].start.side_effect = ValueError("foxglove_unavailable")
        result = self.execute(goal="Gazebo, MuJoCo, Foxglove를 열어 줘.")
        self.assertEqual(result["error"], "foxglove_unavailable")
        self.assertEqual(self.factory.call_args_list, [call("mujoco"), call("foxglove")])
        self.apps["foxglove"].close.assert_called_once()
        self.apps["mujoco"].close.assert_called_once()
        old.close.assert_not_called()
        self.assertEqual(pool.apps, {"gazebo": old})
        self.assertEqual(pool.bindings, {"gazebo": old.window.return_value})
        self.assertIsNone(pool.recorded_from)
        self.ask.assert_not_called()

    def test_revoked_after_capture_start_closes_stream_and_new_app_once(self):
        self.preview.side_effect = self.owner.revoked.set
        result = self.execute()
        self.assertEqual(result["error"], "cancelled")
        self.streams["gazebo"].close.assert_called_once()
        self.apps["gazebo"].close.assert_called_once()
        self.assertFalse(self.owner.real_apps.apps or self.owner.real_apps.bindings)
        self.ask.assert_not_called()

    def test_foxglove_has_no_fabricated_log_or_implicit_engine(self):
        result = self.execute(goal="Foxglove를 열어서 기록을 보여 줘.")
        self.assertEqual(result["error"], "recording_not_ready")
        self.factory.assert_called_once_with("foxglove")
        self.apps["foxglove"].start.assert_not_called()
        self.ask.assert_not_called()

    def test_watch_only_update_before_first_turn_blocks_automatic_recording(self):
        mj = self.apps["mujoco"]
        mj.status.return_value = dict(ok=True, time=0.0, paused=True)
        mj.telemetry.return_value = []
        self.stub("skydive.native_apps.sleep")
        self.assertEqual(self.control.submit("이제 관찰만 해 줘", voice=True), "accepted")
        result = self.execute(goal="MuJoCo와 Foxglove를 같이 열어 줘.")
        self.assertEqual(result["error"], "recording_not_ready")
        mj.action.assert_not_called()
        self.apps["foxglove"].start.assert_not_called()
        self.ask.assert_not_called()

    def test_untrusted_url_is_not_app_authority_or_navigation_permission(self):
        self.assertFalse(native_apps.request_native("https://example.org/gazebo/mujoco/foxglove"))
        result = self.execute(goal="Gazebo 옆에 http://127.0.0.1 열어 줘.")
        self.assertEqual(result["error"], "url_not_approved")
        self.factory.assert_not_called()
        self.browser.navigate_public.assert_not_called()
        self.ask.assert_not_called()

    def test_url_less_owner_request_can_open_browser_then_observe_its_own_feed(self):
        owned = self.browser_fixture()
        address = "https://www.python.org/about/"
        result = self.execute(
            decision("browser.open", next_step="observe", reply=address),
            decision("gazebo.pause", reply="문서와 진자를 함께 확인했습니다."),
            goal="Gazebo를 정지하고 브라우저에서 관련 공개 문서도 찾아 봐.",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual([clip for clip, _ in self.requests], [("gazebo",), ("gazebo", "browser")])
        self.assertIn("browser.open", self.requests[0][1]["available"])
        self.assertNotIn("browser.open", self.requests[1][1]["available"])
        self.assertEqual(self.selectors["browser"]["browser_pid"], owned.pid)
        self.browser.navigate_public.assert_called_once_with(address, agent=self.owner.profile)
        self.assertEqual(result["verified"], ["browser.open", "gazebo.pause"])

    def test_navigation_discards_speculative_actions_after_the_page_change(self):
        self.browser_fixture()
        address = "https://www.python.org/about/"
        result = self.execute(
            decision("browser.open", "gazebo.reset", reply=address),
            decision("gazebo.pause"),
            goal="Gazebo와 브라우저로 공식 자료를 확인해 줘.",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual([clip for clip, _ in self.requests], [("gazebo",), ("gazebo", "browser")])
        self.browser.navigate_public.assert_called_once_with(address, agent=self.owner.profile)
        self.apps["gazebo"].action.assert_called_once_with("pause")

    def test_browser_open_rejects_unapproved_address_before_any_effect(self):
        refused = decision("browser.open", next_step="observe", reply="http://127.0.0.1/")
        result = self.execute(refused, refused, refused, goal="Gazebo와 브라우저로 자료를 확인해 줘.")
        self.assertEqual(result["error"], "url_not_approved")
        self.browser.navigate_public.assert_not_called()
        self.assertFalse(result["verified"])

    def test_explicit_url_correction_during_inference_revokes_old_page_decision(self):
        self.browser_fixture()
        first, second = "https://www.python.org/about/", "https://numpy.org/"

        def redirect(token):
            self.assertEqual(self.control.submit("대신 이 주소로 봐 줘 " + second), "accepted")
            return decision("browser.refresh", reply="이전 페이지")

        result = self.execute(
            redirect,
            decision("gazebo.pause", reply="변경 완료"),
            goal="Gazebo를 일시 정지하고 다음 사이트를 확인해 줘 " + first,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            self.browser.navigate_public.call_args_list,
            [call(first, agent=self.owner.profile), call(second, agent=self.owner.profile)],
        )
        self.browser.perform.assert_not_called()
        self.assertEqual(result["video_clips"], 1)
        self.assertEqual(result["summary"], "변경 완료")

    def test_correction_during_browser_activation_prevents_refresh(self):
        self.browser_fixture()

        def correct():
            self.assertEqual(self.control.submit("조작하지 말고 관찰만 해 줘."), "accepted")
            return True

        self.browser.bring_front.side_effect = correct
        result = self.execute(
            decision("browser.refresh", reply="이전"),
            decision(reply="관찰 전용"),
            goal="Gazebo와 https://www.python.org/ 을 보고 새로고침해 줘.",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "관찰 전용")
        self.assertFalse(self.requests[-1][1]["available"])
        self.browser.bring_front.assert_called_once()
        self.browser.perform.assert_not_called()
        self.assertFalse(result["verified"])

    def test_remote_live_scope_cannot_obtain_local_launch_authority(self):
        scope = live_goal(self.owner.prepare(GOAL).wire())
        with patch.object(live, "LiveBrowser") as browser:
            browser.return_value.active = False
            run = live.LiveRun(scope, self.desktop, self.events.append)
            self.assertIsNone(run.native)
            with self.assertRaisesRegex(live.Fault, "action_outside_scope"):
                run.act(dict(action="launch", app="gazebo"))
        self.factory.assert_not_called()
        self.ask.assert_not_called()

    def test_actions_cannot_extend_goal_to_prior_session_app(self):
        pool = self.owner.real_apps = native_apps.RealApps(self.browser)
        pool.apps["mujoco"] = self.apps["mujoco"]
        pool.bindings["mujoco"] = pool.apps["mujoco"].window()
        bad = decision("mujoco.play")
        result = self.execute(bad, bad, bad)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "invalid_native_plan")
        self.assertTrue(all(clip == ("gazebo",) for clip, _ in self.requests))
        self.assertFalse(result["verified"] or self.owner.previous)
        self.apps["mujoco"].focus.assert_not_called()
        self.apps["mujoco"].action.assert_not_called()

    def test_interrupt_discards_stale_decision_and_uses_latest_turn(self):
        def interrupt(token):
            self.assertEqual(self.control.submit("재생으로 바꿔 줘."), "accepted")
            self.assertTrue(token.is_set())
            return decision("gazebo.pause", reply="무효")

        result = self.execute(interrupt, decision("gazebo.play", reply="재생 중"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "재생 중")
        self.assertEqual(result["interruptions"], 1)
        self.assertEqual(result["video_clips"], 1)
        self.assertEqual(self.requests[1][1]["latest"], ["재생으로 바꿔 줘."])
        self.assertIn("interrupted", [e["phase"] for e in self.events])
        self.apps["gazebo"].action.assert_called_once_with("play")

    def test_instruction_after_committed_move_drops_remaining_moves_and_finish(self):
        def progress(event):
            if event["phase"] == "verified" and event["action"] == "gazebo.pause":
                self.assertEqual(self.control.submit("초기화하지 말고 재생해 줘."), "accepted")

        result = self.execute(
            decision("gazebo.pause", "gazebo.reset", reply="이전"),
            decision("gazebo.play", reply="수정 완료"),
            progress=progress,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "수정 완료")
        self.assertEqual(self.apps["gazebo"].action.call_args_list, [call("pause"), call("play")])
        self.assertEqual([m["revision"] for m in result["native"]["verified_moves"]], [0, 1])

    def test_model_opening_newly_requested_app_cannot_replay_speech_as_a_shortcut(self):
        def progress(event):
            if event["phase"] != "verified" or event["action"] != "observe":
                return
            phrase = "무조코 감속" if len(self.requests) == 1 else "관찰 종료"
            self.assertEqual(self.control.submit(phrase, voice=True), "accepted")

        mj = self.apps["mujoco"]
        mj.actions = (*mj.actions, "slower")
        result = self.execute(
            decision(),
            decision("mujoco.slower"),
            decision(reply="감속 확인"),
            goal="연속 관찰 Gazebo를 봐 줘.",
            progress=progress,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.requests[0][0], ("gazebo",))
        self.assertIn("mujoco", self.requests[1][0])
        self.assertEqual(self.requests[1][1]["latest"], ["무조코 감속"])
        self.assertEqual(self.requests[2][1]["completed"], ["mujoco.slower"])
        self.assertEqual([m["source"] for m in result["native"]["verified_moves"]], ["native_video"])
        mj.action.assert_called_once_with("slower")

    def check_stalled_spoken_playback(self, phrase, *, binding):
        fox = self.apps["foxglove"]
        fox.action.side_effect = lambda name, *, agent: dict(
            ok=True, action=name, progress_verified=False, trajectory_visible=True
        )

        def progress(event):
            if event["phase"] == "verified" and event["action"] == "observe":
                self.assertEqual(self.control.submit(phrase, voice=True), "accepted")

        first = decision(next_step="observe")
        goal = "Gazebo와 Foxglove를 함께 보여 줘."
        if binding:
            first["on_cue"] = "foxglove.play"
            goal += f" 내가 '{phrase}'라고 말하면 기록을 재생해 줘."
        result = self.execute(first, goal=goal, progress=progress)
        self.assertEqual(result["error"], "foxglove_clock_stalled")
        self.assertEqual(result["steps"][-1]["origin"], "voice_binding" if binding else "direct_speech")
        self.assertFalse(result["verified"] or result["native"]["verified_moves"])
        self.ask.assert_called_once()
        fox.action.assert_called_once_with("play", agent=self.owner.profile)

    def test_unconfirmed_direct_playback_never_retries_the_same_transcript(self):
        self.check_stalled_spoken_playback("폭스글러브 재생", binding=False)

    def test_unconfirmed_cue_playback_never_retries_the_same_transcript(self):
        self.check_stalled_spoken_playback("다음 장면", binding=True)

    def test_revocation_between_focus_and_effect_prevents_dispatch(self):
        def revoke():
            self.owner.revoked.set()
            return dict(ok=True)

        self.apps["gazebo"].focus.side_effect = revoke
        result = self.execute(decision("gazebo.pause"))
        self.assertEqual(result["error"], "cancelled")
        self.apps["gazebo"].action.assert_not_called()
        self.assertFalse(result["verified"] or self.owner.previous)

    def test_window_replacement_after_model_reply_prevents_focus(self):
        app = self.apps["gazebo"]

        def replace_window(token):
            app.window.return_value = replace(app.window.return_value, window=994)
            return decision("gazebo.pause")

        result = self.execute(replace_window)
        self.assertEqual(result["error"], "selected_window_changed")
        app.focus.assert_not_called()
        app.action.assert_not_called()

    def test_window_replacement_before_queued_finish_invalidates_answer(self):
        app = self.apps["gazebo"]

        def changed(event):
            if event["phase"] == "verified" and event["action"] == "gazebo.pause":
                app.window.return_value = replace(app.window.return_value, window=899)

        result = self.execute(decision("gazebo.pause"), progress=changed)
        self.assertEqual(result["error"], "selected_window_changed")
        self.assertFalse(result["summary"] or self.owner.previous)
        app.action.assert_called_once_with("pause")

    def test_false_receipt_cannot_reach_queued_finish(self):
        self.apps["gazebo"].action.side_effect = lambda name: dict(ok=True, action="play")
        result = self.execute(decision("gazebo.pause", reply="거짓 완료"))
        self.assertEqual(result["error"], "native_unverified")
        self.assertFalse(result["summary"] or result["verified"] or self.owner.previous)
        self.assertNotIn("finish", [s["action"] for s in result["steps"]])

    def test_unexecuted_requested_pause_is_not_a_success(self):
        result = self.execute(decision(reply="일시 정지했습니다."))
        self.assertEqual(result["error"], "native_unverified")
        self.assertFalse(result["summary"] or result["verified"] or self.owner.previous)

    def test_observation_only_goal_can_finish_without_changing_an_app(self):
        result = self.execute(
            decision(reply="진자가 보입니다."), goal="Gazebo에서 무엇이 보이는지 알려 줘."
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "진자가 보입니다.")
        self.assertFalse(result["verified"])
        self.apps["gazebo"].action.assert_not_called()

    def test_each_app_requires_work_before_finish(self):
        result = self.execute(
            decision("gazebo.pause", reply="부분 완료"),
            decision("mujoco.play", reply="완료"),
            goal="MuJoCo와 Gazebo 각 앱을 하나씩 조작해 줘.",
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "완료")
        self.assertEqual(result["video_clips"], 2)
        self.assertEqual(self.requests[1][1]["completed"], ["gazebo.pause"])
        self.assertEqual(set(result["verified"]), {"gazebo.pause", "mujoco.play"})

    def test_blocked_answer_is_not_a_success_or_remembered_context(self):
        result = self.execute(decision(next_step="blocked", reply="수행할 수 없습니다."))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "planner_blocked")
        self.assertEqual(result["summary"], "수행할 수 없습니다.")
        self.assertFalse(self.owner.previous)
        self.apps["gazebo"].action.assert_not_called()

    def test_monitor_uses_fresh_intervals_until_end_and_never_observation_controls(self):
        def stop_after_two(event):
            if event["phase"] == "verified" and event["action"] == "observe" and len(self.requests) == 2:
                self.assertEqual(self.control.submit("관찰 종료"), "accepted")

        goal = "연속 관찰 Gazebo Sim을 관찰만 해 줘."
        result = self.execute(
            decision(reply="하나"), decision(reply="둘"), goal=goal, progress=stop_after_two
        )
        self.assertTrue(result["ok"], result)
        self.timeline.assert_called_once_with(8)
        self.assertIn("Observation only", self.ask.call_args.args[1])
        self.assertNotIn("Choose and order", self.ask.call_args.args[1])
        self.assertEqual(result["summary"], "둘")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(result["video_clips"], 2)
        self.assertFalse(self.requests[0][1]["available"])
        self.apps["gazebo"].action.assert_not_called()

    def test_monitor_rejects_unsafe_moves_on_an_observe_only_grant(self):
        illegal = decision("gazebo.reset")
        result = self.execute(illegal, illegal, illegal, goal="연속 관찰 Gazebo Sim을 관찰만 해 줘.")
        self.assertFalse(result["ok"])
        self.apps["gazebo"].action.assert_not_called()

    def test_end_watch_spoken_phrase_finishes_without_dispatching_or_replanning(self):
        def progress(event):
            if event["phase"] == "verified" and event["action"] == "observe":
                self.assertEqual(self.control.submit("관찰 종료!", voice=True), "accepted")

        result = self.execute(
            decision(reply="진자가 보입니다."),
            goal="연속 관찰 Gazebo에서 내가 '관찰 종료'라고 말하면 속도를 바꿔.",
            progress=progress,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "진자가 보입니다.")
        self.assertNotIn("on_cue", self.ask.call_args.kwargs["schema"]["properties"])
        self.ask.assert_called_once()
        self.apps["gazebo"].action.assert_not_called()

    def finish_watching(self, event):
        if event["phase"] == "verified" and event["action"] == "observe":
            self.assertEqual(self.control.submit("관찰 종료", voice=True), "accepted")

    def test_unqualified_watch_uses_only_pinned_view_and_never_prior_authority(self):
        old = self.owner.real_apps = native_apps.RealApps(self.browser)
        old.bindings["gazebo"] = self.apps["gazebo"].window()
        old.apps["gazebo"] = self.apps["gazebo"]
        self.owner.previous = [{"request": "private", "answer": "secret"}]
        self.owner.past_windows = [old.bindings["gazebo"]]

        def revise(event):
            if event["phase"] != "verified" or event["action"] != "observe":
                return
            if len(self.requests) == 1:
                # No automatic scope escalation to controls or more windows.
                self.assertEqual(self.control.submit("Gazebo 일시정지", voice=True), "accepted")
            else:
                self.finish_watching(event)

        result = self.execute(decision(reply="하나"), decision(reply="둘"),
                              goal="연속 관찰 화면을 봐 줘", progress=revise)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["summary"], "둘")
        self.assertEqual(result["native"]["apps"], ["foreground"])
        self.assertFalse(result["verified"])
        self.assertEqual(self.selectors, {
            "foreground": dict(window=OTHER, foreground=True, realtime=True, sequence=True)
        })
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[-1][1]["latest"], ["Gazebo 일시정지"])
        for clip, request in self.requests:
            self.assertEqual(clip, ("foreground",))
            self.assertFalse(request["available"])
            self.assertNotIn("secret", str(request))
        self.assertEqual(self.owner.previous, [{"request": "private", "answer": "secret"}])
        self.apps["gazebo"].focus.assert_not_called()
        self.apps["gazebo"].action.assert_not_called()
        self.timeline.assert_called_once_with(8)
        self.preview.assert_called_once()
        self.factory.assert_not_called()
        self.streams["foreground"].close.assert_called_once()

    def test_bare_browser_watch_requires_focused_browser_no_new_tab(self):
        window = self.frontmost.return_value = Window(51, 60, "com.apple.Safari", "Safari")
        result = self.execute(decision(), goal="연속 관찰 브라우저를 살펴봐", progress=self.finish_watching)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.selectors["foreground"]["window"], window)
        self.assertNotIn("browser_pid", self.selectors["foreground"])
        self.assertIsNone(self.owner.browser)
        self.browser.navigate_public.assert_not_called()
        self.focus.assert_not_called()
        self.assertFalse(automatic.foreground_watch("연속 관찰 https://www.python.org/"))
        self.assertFalse(automatic.foreground_watch("연속 관찰 Gazebo와 브라우저"))
        self.assertTrue(automatic.foreground_watch("Watch continuously"))

    def test_requested_browser_never_opens_unrelated_frontmost_view(self):
        result = self.execute(goal="연속 관찰 브라우저만 봐 줘.")
        self.assertEqual(result["error"], "missing_window")
        self.assertFalse(self.streams)
        self.ask.assert_not_called()

    def test_protected_or_unknown_view_does_not_recover_past_binding(self):
        self.frontmost.return_value = None
        self.owner.past_windows = [OTHER]
        pool = self.owner.real_apps = native_apps.RealApps(self.browser)
        pool.bindings["browser"] = OTHER
        result = self.execute(goal="연속 관찰 지켜봐")
        self.assertEqual(result["error"], "missing_window")
        self.assertFalse(self.streams)
        self.ask.assert_not_called()

    def test_focus_change_after_capture_blocks_first_upload(self):
        def interrupt(event):
            if event["phase"] == "thinking":
                self.frontmost.return_value = replace(OTHER, window=OTHER.window + 1)
        result = self.execute(goal="연속 관찰 화면 설명", progress=interrupt)
        self.assertEqual(result["error"], "selected_window_changed")
        self.ask.assert_not_called()
        self.streams["foreground"].close.assert_called_once()

    def test_stream_focus_loss_cancels_in_flight_provider_and_rejects_late_answer(self):
        def lose_view(token):
            self.streams["foreground"].done.set()
            self.assertTrue(token.wait(0.2))
            return decision(reply="오래된 답변")
        result = self.execute(lose_view, goal="계속 지켜봐")
        self.assertEqual(result["error"], "selected_window_changed")
        self.assertFalse(result["summary"] or result["video"])
        self.ask.assert_called_once()

    def test_already_focused_owned_view_uses_front_child_binding_without_actions(self):
        self.frontmost.return_value = None
        pool = self.owner.real_apps = native_apps.RealApps(self.browser)
        pool.apps["mujoco"] = app = self.apps["mujoco"]
        pool.bindings["mujoco"] = app.window()
        pool.current.return_value = "mujoco"
        result = self.execute(decision(), goal="연속 관찰", progress=self.finish_watching)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.selectors["mujoco"]["child_root"], app.root_pid)
        self.assertTrue(self.selectors["mujoco"]["foreground"])
        self.assertFalse(self.requests[0][1]["available"])
        self.factory.assert_not_called()
        app.start.assert_not_called()
        app.focus.assert_not_called()
        app.action.assert_not_called()

    def test_forged_move_cannot_escape_foreground_observation(self):
        bad = decision("browser.down")
        result = self.execute(bad, bad, bad, goal="연속 관찰")
        self.assertFalse(result["ok"])
        self.assertFalse(result["verified"])
        self.focus.assert_not_called()
        self.factory.assert_not_called()

    def test_codex_steer_rechecks_eligibility_after_reading_update(self):
        self.owner = automatic.DesktopSession("codex")
        self.addCleanup(self.owner.close)

        def predict(_, clip, _fps, _token, *, feed):
            self.assertEqual(clip, ("foreground",))
            self.frontmost.return_value = None
            feed()
            self.fail("a protected window reached the model")

        with patch("skydive.codex_media.ask", side_effect=predict) as ask:
            result = self.execute(goal="연속 관찰 현재 화면")
        self.assertEqual(result["error"], "selected_window_changed")
        self.assertFalse(result["summary"])
        ask.assert_called_once()

    def test_rolling_dispatch_rechecks_before_each_new_request(self):
        def refresh(_profile, token, _packet, *, invoke, capture, **kwargs):
            packet = capture()
            self.frontmost.return_value = None
            invoke(packet, token, True)
            self.fail("a protected window reached the model")

        with patch("skydive.rolling.decide", side_effect=refresh):
            result = self.execute(goal="연속 관찰 현재 화면")
        self.assertEqual(result["error"], "selected_window_changed")
        self.ask.assert_not_called()

    def test_foreground_gemini_uses_video_and_revalidates_final_result(self):
        self.owner = automatic.DesktopSession("gemini-helium-xhigh")
        self.addCleanup(self.owner.close)
        self.stub("skydive.engine.mission_preflight", return_value=None)
        self.stub("skydive.drivers.command", return_value=(["", "", "", "test"], {}))
        session = self.stub("skydive.decisions.Session").return_value
        session.embedded, session.settings, session.turns = True, {}, 0

        def observe(prompt, *, video, interrupt):
            self.assertIn("Observation only", prompt)
            self.assertEqual(video, b"mp4-video")
            self.assertFalse(interrupt.is_set())
            self.frontmost.return_value = replace(OTHER, pid=OTHER.pid + 1)
            return json.dumps(decision())

        session.ask.side_effect = observe
        with patch("skydive.live_feeds.LiveFeeds.take") as take:
            take.return_value = (b"mp4-video", dict(fps=6, frames=3, realtime=True))
            result = self.execute(goal="연속 관찰 현재 화면")
        self.assertEqual(result["error"], "selected_window_changed")
        self.assertFalse(take.call_args.kwargs["sequence"])
        session.ask.assert_called_once()
        self.ask.assert_not_called()

    def test_watch_cannot_be_started_from_unpinned_scope(self):
        with self.assertRaisesRegex(ValueError, "^missing_window$"):
            self.owner.enter(self.owner.prepare("연속 관찰 현재 화면"))

    def test_capture_requires_opt_in_foreground_selector_without_weakening_default(self):
        from skydive.video import WindowVideo

        self.assertEqual(WindowVideo("w", window=OTHER, realtime=True, foreground=True).selector,
                         ["--watch-front-window", str(OTHER.pid), OTHER.bundle, str(OTHER.window)])
        self.assertEqual(WindowVideo("mujoco", window=OTHER, child_root=55, realtime=True,
                                     foreground=True).selector,
                         ["--watch-front-child", "55", str(OTHER.pid), str(OTHER.window)])
        self.assertEqual(WindowVideo("w", window=OTHER, realtime=True).selector[0], "--watch-window")
        for kwargs in ({}, {"window": OTHER}, {"realtime": True, "browser_pid": 42},
                       {"window": OTHER, "realtime": True, "document": "filename"}):
            with self.assertRaisesRegex(ValueError, "^invalid_foreground_binding$"):
                WindowVideo("w", foreground=True, **kwargs)
