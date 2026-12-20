"""Pure and mocked simulation controls. No desktop, network, camera or provider."""

import json
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from skydive import automatic, live, sim_control as sim
from skydive.live_scope import Window
from skydive.steering import Steering


def batch(*ops, text="done"):
    return json.dumps(dict(ops=list(ops), text=text))


class Contracts(TestCase):
    def test_addresses_and_mentions_have_distinct_meanings(self):
        self.assertEqual(sim.start_target(" /MuJoCo: check"), "mujoco")
        self.assertEqual(sim.start_target("@가제보에서 높이를 바꿔"), "gazebo")
        self.assertIsNone(sim.start_target("먼저 MuJoCo 확인"))
        self.assertIsNone(sim.start_target("https://example.org/gazebo"))
        self.assertEqual(sim.targets("가제보 MuJoCo Gazebo"), ["gazebo", "mujoco"])
        self.assertEqual(sim.targets("https://gazebo.example.org/mujoco SimMuJoCo"), [])

    def test_contract_caps_batch_and_rejects_unknown_or_ambiguous_output(self):
        choices = ["pause", "reset", "note", "observe", "finish", "blocked"]
        schema = sim.schema(choices, 22)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["ops"]["maxItems"], sim.MAX_OPS)
        self.assertEqual(schema["properties"]["ops"]["items"]["enum"], choices)
        wrapped = "```json\n" + batch("pause", "finish") + "\n```"
        self.assertEqual(sim.decode(wrapped, choices, 2), (["pause", "finish"], "done"))
        for bad in [
            None,
            "[]",
            "{",
            batch(),
            batch("pause", "reset", "finish"),
            batch("pause", "pause"),
            batch("finish", "reset"),
            batch("observe", "pause"),
            batch("pause", "blocked"),
            batch("blocked", text=" "),
            batch("note", text=""),
            batch("note", text="x" * 1801),
            batch("pause", text="bad\x00text"),
            batch("shell"),
            batch(1),
            '{"ops":["pause"],"ops":["reset"],"text":""}',
            '{"ops":["pause"],"text":"","path":"unapproved"}',
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sim.decode(bad, choices, 2)

    def test_cross_app_sequence_is_validated_before_effects(self):
        self.assertTrue(
            sim.valid_sequence("gazebo", ["target_right", "foxglove", "log_play", "finish"], ())
        )
        self.assertTrue(sim.valid_sequence("mujoco", ["note", "show_note", "finish"], ()))
        for ops in (
            ["log_play", "foxglove"],
            ["foxglove", "pause"],
            ["show_note", "note"],
            ["pause", "play"],
            ["trail_red", "trail_green"],
            ["top", "side"],
            ["gravity_up", "gravity_down"],
            ["target_left", "target_right"],
            ["faster", "slower"],
            ["browser", "reset"],
            ["note", "show_note", "observe"],
        ):
            with self.subTest(ops=ops):
                self.assertFalse(sim.valid_sequence("mujoco", ops, ()))


class LabTests(TestCase):
    def stub(self, target, **options):
        handle = patch(target, **options)
        self.addCleanup(handle.stop)
        return handle.start()

    def setUp(self):
        self.stub("subprocess.Popen", side_effect=AssertionError("unexpected process"))
        self.stub("socket.getaddrinfo", side_effect=AssertionError("unexpected network"))
        self.stub("skydive.automatic.current_window", return_value=None)
        self.stub("skydive.live.native_action", side_effect=AssertionError("unexpected window control"))
        self.stub("skydive.live.Workspace", side_effect=AssertionError("unexpected file creation"))
        self.browser = self.stub("skydive.automatic.LiveBrowser").return_value
        self.browser.active = False
        self.session = automatic.DesktopSession("codex")
        self.lab = self.session.lab = sim.Lab(self.session)
        self.stop = Event()
        self.control = Steering(self.stop)
        self.engine = Mock(stopped=self.stop, steering=self.control)
        self.viewer = Mock(closed=False)
        self.viewer.command.return_value = {}
        self.viewer.video.return_value = (
            b"fixture",
            {"frames": 4, "fps": 6, "app": "mujoco", "realtime": True, "moving": True},
        )
        self.factory = self.stub("skydive.sim_control.PhysicsWindow")
        self.factory.return_value.start.return_value = self.viewer
        self.fox = self.stub("skydive.foxglove_lab.FoxgloveLab").return_value
        self.fox.window.return_value = Window(51, 52, "org.example.Fox", "Preview")
        self.fox.start.return_value = {"ok": True}
        self.fox.action.return_value = dict(
            ok=True, progress_verified=True, trajectory_visible=True, playing=True
        )
        self.ask = self.stub("skydive.frame_media.ask")
        self.events = []
        self.run = live.LiveRun(
            self.session.prepare("MuJoCo 화면을 확인해 줘"),
            self.engine,
            self.events.append,
            automatic=self.session,
        )
        self.run.browser = self.browser
        self.run.lab = self.lab
        self.run.step = 1
        self.addCleanup(self.session.close)

    def show(self):
        self.lab.show(self.run, "mujoco")
        self.viewer.command.assert_called_once_with("focus")

    def test_reuses_its_own_window_and_detaches_preview(self):
        self.show()
        self.lab.show(self.run, "mujoco")
        self.assertEqual(self.factory.return_value.start.call_count, 1)
        self.assertEqual(self.viewer.preview, self.control.preview)
        self.lab.detach()
        self.assertIsNone(self.viewer.preview)
        self.session.revoked.set()
        with self.assertRaises(ValueError):
            self.lab.show(self.run, "mujoco")
        with self.assertRaises((ValueError, live.Fault)):
            self.lab.perform(self.run, "pause")
        with self.assertRaises(ValueError):
            self.lab.capture(self.run, self.stop)
        self.viewer.video.assert_not_called()

    def test_stop_during_startup_does_not_focus_the_new_window(self):
        def starting():
            self.stop.set()
            return self.viewer

        self.factory.return_value.start.side_effect = starting
        with self.assertRaisesRegex(live.Fault, "cancelled"):
            self.lab.show(self.run, "gazebo")
        self.viewer.command.assert_not_called()
        self.lab.close()
        self.viewer.close.assert_called_once()

    def test_wrong_website_or_old_revision_does_not_supply_evidence(self):
        self.show()
        self.browser.active = True
        self.browser.bound_page.return_value = "https://example.org/old"
        self.run.user_goal = "MuJoCo 브라우저 페이지 https://example.org/new 확인해 메모해 줘"
        self.run.seen_pages.add("https://example.org/old")
        choices = self.lab.choices(self.run)
        self.assertEqual(self.lab.page, "https://example.org/new")
        self.assertNotIn("note", choices)
        self.run.user_goal = "MuJoCo에서 높이 올려 줘"
        self.run.revision = 1
        self.run.turn = Mock(messages=("내리다",))
        self.run.recent_actions = [
            dict(active="mujoco", revision=0, ok=True, action="height_down"),
            dict(active="gazebo", revision=1, ok=True, action="height_down"),
        ]
        with self.assertRaisesRegex(ValueError, "unverified_sim_result"):
            self.lab.check_finish(self.run)
        self.run.recent_actions.append(dict(active="mujoco", revision=1, ok=True, action="height_down"))
        self.lab.check_finish(self.run)

    def test_other_apps_are_not_allowed_without_user_mentions(self):
        self.show()
        for target in ("gazebo", "foxglove", "log_play", "terminal", "chrome"):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "action_outside_scope"):
                self.lab.perform(self.run, target)
        self.factory.assert_called_once()
        self.fox.start.assert_not_called()
        self.fox.action.assert_not_called()

    def test_url_fragments_do_not_grant_actions_or_truncated_sites(self):
        self.show()
        for url in (
            "https://example.org/report?private",
            "https://example.org/report#private",
            "https://example.org/report%20private",
            "https://127.0.0.1/",
        ):
            self.run.user_goal = "MuJoCo " + url
            self.assertNotIn("browser", self.lab.choices(self.run))
        self.run.user_goal = "MuJoCo https://foxglove.example.org/gazebo/note/pdf/finder"
        self.assertFalse(
            {"foxglove", "gazebo", "note", "pdf", "show_pdf"} & set(self.lab.choices(self.run))
        )
        self.run.user_goal = "MuJoCo https://example.org/about/"
        self.assertIn("browser", self.lab.choices(self.run))
        self.assertEqual(self.lab.page, "https://example.org/about/")
        self.run.user_goal += " https://example.org/other/"
        self.assertNotIn("browser", self.lab.choices(self.run))
        self.assertIsNone(self.lab.page)

    def test_prompt_uses_visual_input_and_scoped_identifiers_only(self):
        self.show()
        self.run.user_goal = "MuJoCo 노트 PDF 파인더"
        self.run.windows = {"w1": Window(1, 2, "private.bundle", "Sample")}
        self.viewer.frames = [({"state": {"colour": "hidden-oracle"}}, None)]
        self.ask.return_value = (
            batch("trail_blue", "note", "pdf", "show_pdf", "finish", text="내용"),
            "model",
        )
        effects = self.lab.plan(self.run)
        self.assertEqual(effects[3], dict(action="reveal", kind="pdf"))
        self.assertEqual(effects[2], dict(action="pdf", text="내용"))
        profile, prompt, clip, token = self.ask.call_args.args
        self.assertEqual((profile, clip), ("codex", b"fixture"))
        self.assertIs(token, self.stop)
        self.assertNotIn("hidden-oracle", prompt)
        self.assertNotIn("private.bundle", prompt)
        self.assertEqual(self.viewer.video.call_args.kwargs["since"], self.lab.since)
        self.assertEqual(self.ask.call_args.kwargs["fps"], 6)
        self.assertEqual(self.run.video[0]["frames"], 4)

    def test_model_change_and_conflicting_actions_prevent_dispatch(self):
        self.show()
        self.ask.return_value = batch("pause", "play"), "stable"
        with self.assertRaisesRegex(ValueError, "conflicting_operations"):
            self.lab.plan(self.run)
        self.ask.return_value = batch("pause", "finish"), "different"
        with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
            self.lab.plan(self.run)
        self.viewer.command.assert_called_once_with("focus")

    def test_change_during_player_launch_keeps_source_and_cancels_old_playback(self):
        self.show()
        self.run.user_goal = "MuJoCo Foxglove"
        self.run.turn = self.control.begin(float("inf"))
        self.assertTrue(self.control.commit(self.run.turn))

        def start(samples, before_effect, agent):
            self.assertEqual(agent, self.run.agent)
            self.control.speaking()
            before_effect()
            self.fail("old startup survived speech")

        self.fox.start.side_effect = start
        with self.assertRaisesRegex(live.Fault, "interrupted"):
            self.lab.perform(self.run, "foxglove")
        self.assertEqual(self.run.active, "mujoco")
        self.assertNotIn("foxglove", self.run.verified)
        self.fox.action.assert_not_called()

    def test_log_requires_same_window_progress_and_visible_trajectory(self):
        self.show()
        self.run.user_goal = "MuJoCo Foxglove"
        samples = [dict(t=0.0, x=1.0, z=2.0), dict(t=0.1, x=2.0, z=1.0)]
        self.viewer.command.return_value = samples
        self.lab.perform(self.run, "foxglove")
        self.fox.start.assert_called_once_with(
            samples=samples, before_effect=self.run.before_effect, agent=self.run.agent
        )
        self.assertEqual(self.run.active, "foxglove")
        self.fox.action.return_value = dict(ok=True, progress_verified=False, trajectory_visible=True)
        with self.assertRaisesRegex(ValueError, "foxglove_clock_stalled"):
            self.lab.perform(self.run, "log_play")
        self.assertNotIn("log_play", self.run.verified)
        self.fox.action.return_value = dict(
            ok=True, progress_verified=True, trajectory_visible=True, playing=True
        )
        self.lab.perform(self.run, "log_play")
        self.assertTrue(self.lab.playback_verified)
        self.assertNotIn("log_play", self.lab.choices(self.run))
        self.run.user_goal += " 일시정지"
        self.fox.window.return_value = None
        with self.assertRaisesRegex(ValueError, "selected_window_changed"):
            self.lab.perform(self.run, "log_pause")
        self.assertEqual(self.fox.action.call_args_list, [call("play", agent=self.run.agent)] * 2)

    def test_all_windows_closed_even_on_one_failure(self):
        self.show()
        other = self.lab.windows["gazebo"] = Mock()
        self.viewer.close.side_effect = OSError("fixture")
        with self.assertRaisesRegex(RuntimeError, "simulator_cleanup_failed"):
            self.lab.close()
        other.close.assert_called_once()
        self.assertFalse(self.lab.windows)

    def test_foxglove_identity_change_during_capture_drops_the_clip(self):
        self.run.active = "foxglove"
        self.lab.fox = self.fox
        self.lab.fox_window = self.fox.window.return_value
        self.fox.window.side_effect = [self.lab.fox_window, None]
        self.run.vision.read = Mock(return_value=b"discard this clip")
        with self.assertRaisesRegex(ValueError, "selected_window_changed"):
            self.lab.plan(self.run)
        self.ask.assert_not_called()

    def test_new_instruction_discards_pending_old_operations(self):
        self.run.lab = None
        self.run.browser = None
        self.run.step = 0
        self.ask.side_effect = [
            (batch("pause", "gravity_up", "finish"), "fixed"),
            (batch("gravity_down", "finish"), "fixed"),
        ]

        def effect(name):
            if name == "pause":
                self.control.submit("중력은 반대로 낮춰 주세요.", voice=True)
            return {"ok": True}

        self.viewer.command.side_effect = effect
        result = self.run.run()
        self.assertTrue(result["ok"], result)
        self.assertEqual(
            self.viewer.command.call_args_list, [call("focus"), call("pause"), call("gravity_down")]
        )
        self.assertNotIn("gravity_up", result["verified"])
        self.assertIn("중력은 반대로", self.ask.call_args_list[-1].args[1])
        self.assertEqual(self.ask.call_count, 2)
        self.assertTrue(self.control.closed)

    def test_interrupted_visual_turn_has_no_stale_action(self):
        self.run.lab = None
        self.run.browser = None
        self.run.step = 0

        def respond(*args, **kwargs):
            if self.ask.call_count == 1:
                self.control.submit("높이 낮춰 주세요.", voice=True)
                return batch("height_up", "finish"), "fixed"
            return batch("height_down", "finish"), "fixed"

        self.ask.side_effect = respond
        result = self.run.run()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.viewer.command.call_args_list, [call("focus"), call("height_down")])
        self.assertEqual(result["interruptions"], 1)
        self.assertEqual(len(result["video"]), 1)
        self.assertTrue(any(e["phase"] == "interrupted" for e in self.events))


class VisualContracts(TestCase):
    def test_correction_removes_previous_direction_without_choosing_an_effect(self):
        for noun, pair in (
            ("중력", ("gravity_up", "gravity_down")),
            ("발사 높이", ("height_up", "height_down")),
            ("속도", ("faster", "slower")),
        ):
            text = noun + "를 올려 줘"
            controls = sim.scoped_commands(text, ("내리다.",))
            self.assertNotIn(pair[0], controls)
            self.assertIn(pair[1], controls)
            self.assertEqual(sim.direction_scope(text, ("내리다.",))[1], 0)
        self.assertIsNone(sim.direction_scope("중력과 높이", ["내리다"]))
        self.assertIsNone(sim.direction_scope("중력", ["낮추지 마"]))
        self.assertIsNone(sim.direction_scope("그냥 식을 읽어", ["내리다"]))
        self.assertEqual(set(sim.scoped_commands("자유롭게 실험해 줘", ())), set(sim.COMMANDS))

    def test_missing_effects_are_not_claimed_or_inserted(self):
        goal = "궤적을 켜고 메모해 줘"
        self.assertEqual(sim.outstanding(goal, (), ["trail_green"]), ["note"])
        self.assertEqual(sim.outstanding(goal, (), ["note", "trail_blue"]), [])
        self.assertEqual(sim.outstanding(goal, ("대신 지금 멈춰",), []), [])
        self.assertEqual(sim.outstanding("Foxglove에서 열고 재생해 줘", (), ["foxglove"]), ["log_play"])

    def test_success_requires_matching_primitive_even_after_additive_updates(self):
        self.assertIn("gravity", sim.outstanding("중력 올려 줘", (), []))
        self.assertIn("gravity", sim.outstanding("중력 올려 줘", ("더 보여줘",), ["gravity_down"]))
        self.assertNotIn("gravity", sim.outstanding("중력 올려 줘", ("내리다",), ["gravity_down"]))
        self.assertIn("height", sim.outstanding("높이를 올려 줘", ("내리다",), ["height_up"]))
        self.assertIn("note", sim.outstanding("메모해 줘", ("참고할 내용",), []))

    def test_compact_grammar_leaves_real_choices_and_validates_dependencies(self):
        choices = [
            "height_up",
            "target_left",
            "target_right",
            "foxglove",
            "log_play",
            "observe",
            "finish",
            "blocked",
        ]
        contract = sim.compact_schema("gazebo", choices, 6, (), ["height"])
        offered = contract["properties"]["ops"]["enum"]
        self.assertIn("blocked", offered)
        self.assertNotIn("finish", offered)
        for op in (
            "height_up",
            "target_left",
            "target_right",
            "foxglove",
            "foxglove,log_play",
            "target_right,height_up",
            "height_up,target_left",
        ):
            self.assertIn(op, offered)
        self.assertNotIn("target_left,target_right", offered)
        self.assertNotIn("log_play,foxglove", offered)
        self.assertNotIn("foxglove,height_up", offered)
        for option in offered:
            raw = json.dumps(dict(ops=option, next="finish", text="관찰 결과"))
            ops, _ = sim.decode(sim.unpack_plan(raw, contract), choices, 6)
            self.assertTrue(sim.valid_sequence("gazebo", ops, ()))
        for invalid in (
            {"ops": "height_up", "next": "launch", "text": ""},
            {"ops": "foxglove,click", "next": "finish", "text": ""},
        ):
            with self.assertRaises(ValueError):
                sim.unpack_plan(json.dumps(invalid), contract)
        self.assertIsNone(sim.compact_schema("mujoco", list(sim.COMMANDS), 9, ()))

    def test_response_never_contains_host_inferred_scene_information(self):
        self.assertEqual(
            set(sim.Lab.gesture_options(["trail_red", "trail_blue", "trail_green"], ["trail"])),
            {"trail_red", "trail_blue", "trail_green"},
        )
        self.assertEqual(
            sim.Lab.gesture_options(["target_left", "target_right"], ["target"]),
            ["target_left", "target_right"],
        )
        self.assertEqual(sim.Lab.gesture_options(["target_right"], ["target"]), [])

    def test_muse_warmup_only_for_active_explicit_local_profile(self):
        with patch("skydive.muse_media.prewarm", return_value="muse-glimmer-1.5:30b") as warm:
            for label in ("codex", "gemini-first", "ollama-vl"):
                self.assertFalse(automatic.DesktopSession(label).warm_muse())
            session = automatic.DesktopSession("muse-glimmer-1.5")
            self.assertFalse(session.preload())
            warm.assert_not_called()
            self.assertTrue(session.warm_muse())
            session.loader.join(2)
            self.assertTrue(session.loaded)
            warm.assert_called_once_with(session.revoked)
            session.close()
            self.assertFalse(session.warm_muse())


class LastDocument(TestCase):
    def simulate(self, data, profile="muse-glimmer-1.5"):
        from types import SimpleNamespace

        run = SimpleNamespace(agent=profile, user_goal="관찰 결과와 제목을 메모해 줘")
        response = json.dumps(data, ensure_ascii=False)
        with (
            patch("skydive.muse_media.plan", return_value=(response, "verified")) as local,
            patch("skydive.frame_media.ask", return_value=(response, "verified")) as other,
        ):
            raw, model = sim.Lab.final_document(run, b"live", dict(fps=6), Event(), ["switch"], "note")
            selected = local if profile == "muse-glimmer-1.5" else other
            self.assertEqual(selected.call_count, 1)
            self.assertIn(b"live", selected.call_args.args)
            self.assertEqual(model, "verified")
        return json.loads(raw)

    def test_explicit_write_and_completion_require_both_model_fields(self):
        for profile in ("muse-glimmer-1.5", "ollama-vl"):
            result = self.simulate(
                dict(decision="save_and_finish", title="Sample", body="Moving payload"), profile
            )
            self.assertEqual(result, {"ops": ["note", "finish"], "text": "Sample\nMoving payload"})
        for content in ("Sample", ""):
            with self.assertRaisesRegex(ValueError, "unverified_sim_result"):
                self.simulate(dict(decision="save_and_finish", title="Sample", body=content))

    def test_continue_and_refusal_do_not_write_a_file(self):
        for choice, expected in (("continue", "observe"), ("blocked", "blocked")):
            result = self.simulate(dict(decision=choice, title="", body=""))
            self.assertEqual(result["ops"], [expected])
        with self.assertRaisesRegex(ValueError, "invalid_sim_plan"):
            self.simulate(dict(decision="launch", title="", body=""))

    def test_priority_only_restricts_unrelated_window_changes(self):
        choices = ["gravity_down", "trail_green", "browser", "finish", "blocked"]
        available = sim.compact_schema("mujoco", choices, 6, (), ["gravity"], priority="gravity_down")
        offered = available["properties"]["ops"]["enum"]
        self.assertIn("blocked", offered)
        self.assertIn("trail_green", offered)
        self.assertIn("gravity_down,browser", offered)
        self.assertIn("trail_green,gravity_down,browser", offered)
        self.assertNotIn("browser", offered)
        self.assertNotIn("trail_green,browser", offered)
