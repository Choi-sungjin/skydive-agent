"""Offline tests for reviewed RGB grants. No GUI, capture, service or executable."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from skydive.profiles import CLAUDE, CODEX
from skydive import agent, drivers, engine, frame_media, goals, live_scope, video
from skydive.inbox import Inbox
from skydive.safety import Gate

try:
    import numpy as np
except ImportError:
    np = None


GOAL = "선택한 범위 안에서만 작업해 주세요."
CONTEXT = "승인 창에서만 확인할 맥락"
OPTIONAL = (*CODEX, *CLAUDE, "grok")
LOCAL_VISUAL = ("ollama-vl", "muse-glimmer-1.5")
VISUAL = (*OPTIONAL, *LOCAL_VISUAL)
WINDOW = dict(pid=222, window=444, bundle="org.example.Demo", name="Demo")
READY = dict(ok=True, permission=True, width=768, height=480, fps=2, format="BGRA")
DONE = '{"action":"finish","summary":"확인했습니다."}'


class Offline(TestCase):
    def stub(self, name, **options):
        mock = patch(name, **options)
        self.addCleanup(mock.stop)
        return mock.start()

    def setUp(self):
        self.stub("subprocess.Popen", side_effect=AssertionError("unexpected process"))
        self.stub("socket.socket.connect", side_effect=AssertionError("unexpected network"))
        self.stub("skydive.drivers.query", side_effect=AssertionError("unexpected controls fallback"))
        self.stub("skydive.drivers.run_cli", side_effect=AssertionError("unexpected text fallback"))
        self.stub("skydive.decisions.Session", side_effect=AssertionError("unexpected Gemini fallback"))
        self.stub("skydive.video.load_model", side_effect=AssertionError("unexpected local model"))
        self.stub("skydive.video.describe", side_effect=AssertionError("unexpected caption"))
        self.stub("skydive.video.numeric_changes", side_effect=AssertionError("unexpected OCR"))


class GrantTests(Offline):
    def setUp(self):
        super().setUp()
        gate = Gate()
        gate.ready()
        self.inbox = Inbox(gate, ["workspace"])
        self.request = self.stub("skydive.agent.request", side_effect=self.inbox.receive)

    def test_profile_discovery_distinguishes_mp4_frames_and_metadata(self):
        status = self.inbox.receive(dict(op="status"))
        info = agent.call("skydive_capabilities", {})
        self.assertEqual(set(info["direct_frames"]), set(VISUAL))
        self.assertEqual(set(status["frame_planners"]), set(VISUAL))
        self.assertTrue(set(info["direct_video"]).isdisjoint(info["direct_frames"]))
        self.assertEqual(frame_media.LOCALS, LOCAL_VISUAL)
        self.assertNotIn("ollama", status["live_transports"])
        for profile in (*VISUAL, *drivers.DIRECT):
            expected = ("ordered-rgb" if profile in LOCAL_VISUAL else
                        "video/mp4" if profile in drivers.DIRECT else "controls")
            self.assertEqual(status["live_transports"][profile], expected)

    def test_both_scopes_require_real_boolean_and_preserve_disclosure(self):
        for factory in (goals.mission, live_scope.live_goal):
            for profile in VISUAL:
                with self.subTest(scope=factory.__name__, profile=profile):
                    data = dict(goal=GOAL, context=CONTEXT, planner=profile)
                    self.assertEqual(factory(data).frames, profile in LOCAL_VISUAL)
                    approved = factory(dict(data, frames=True))
                    self.assertIn(frame_media.notice(profile), approved.describe())
                    self.assertNotIn("MP4", approved.describe())
                    self.assertEqual(factory(agent.fields(approved)), approved)
                    self.assertTrue(approved.wire()["frames"])
                    if profile in OPTIONAL:
                        denied = factory(dict(data, frames=False))
                        self.assertFalse(denied.wire()["frames"])
                        self.assertNotIn(frame_media.notice(profile), denied.describe())
                        self.assertNotEqual(approved, denied)
                    else:
                        with self.assertRaisesRegex(ValueError, "unsupported_frame_profile"):
                            factory(dict(data, frames=False))
                    for value in (None, 0, 1, "true", [], {}):
                        with self.assertRaisesRegex(ValueError, "unsupported_frame_profile"):
                            factory(dict(data, frames=value))

    def test_unsupported_profiles_cannot_request_frames(self):
        for name in ("skydive_live", "skydive_mission"):
            for profile in ("local", "ollama", "unregistered", *drivers.DIRECT):
                with self.subTest(name=name, profile=profile), self.assertRaises(ValueError):
                    agent.call(name, dict(goal=GOAL, planner=profile, frames=True))
            for options in ({}, {"frames": False}):
                with self.subTest(name=name, options=options), self.assertRaises(ValueError):
                    agent.call(name, dict(goal=GOAL, planner="ollama", **options))
        self.request.assert_not_called()
        self.assertEqual(self.inbox.pending(), [])

    def test_cli_frames_and_omitted_flag_cannot_be_silently_interchanged(self):
        for verb in ("live", "mission"):
            for profile, flags, expected in [("codex", [], False), ("codex", ["--frames"], True),
                                             ("ollama-vl", [], True), ("muse-glimmer-1.5", [], True)]:
                with self.subTest(verb=verb, flags=flags, profile=profile), \
                        patch("sys.argv", ["run-agent", verb, "--planner", profile, *flags]), \
                        patch("skydive.agent.read_stdin", return_value=GOAL), redirect_stdout(StringIO()) as output:
                    self.assertEqual(agent.main(), 0)
                    reply = json.loads(output.getvalue())
                    self.assertTrue(reply["approval_required"])
                    self.assertNotIn(GOAL, output.getvalue())
                    ticket, = self.inbox.pending()
                    self.assertIs(ticket.command.frames, expected)
                    self.inbox.reject(ticket)
                    self.assertIsNone(ticket.command)
                    self.assertFalse(self.inbox.claim(ticket))

    def test_grant_does_not_expand_sites_outputs_or_window_access(self):
        data = dict(goal=GOAL, planner="codex", frames=True, context=CONTEXT)
        for name, changes in [
            ("skydive_live", dict(sites=["https://127.0.0.1"])),
            ("skydive_live", dict(browser=False, sites=["https://example.com/"])),
            ("skydive_live", dict(windows=[WINDOW])),
            ("skydive_mission", dict(outputs=["finder"])),
            ("skydive_mission", dict(sources=["file:///tmp/file"])),
        ]:
            with self.subTest(name=name, changes=changes), self.assertRaises(ValueError):
                agent.call(name, dict(data, **changes))
        self.request.assert_not_called()
        scope = live_scope.live_goal(dict(data, browser=False, windows=[WINDOW]))
        rejected = self.inbox.receive(dict(op="submit", agent="client", command=scope.wire()))
        self.assertEqual(rejected, {"ok": False, "error": "local_window_picker_required"})
        self.assertEqual(self.inbox.pending(), [])

    def test_atlas_deduplication_cannot_change_existing_reviewed_transport(self):
        payload = dict(planner="grok", goal=GOAL, frames=False)
        for frames, accepted in [(False, True), (True, False)]:
            with patch("skydive.agent.read_stdin", return_value=json.dumps(dict(payload, frames=frames))):
                reply = agent.atlas("workspace_live")
                self.assertEqual(reply["ok"], accepted)
                if not accepted:
                    self.assertEqual(reply["error"], "atlas_node_busy")
        ticket, = self.inbox.pending()
        self.assertFalse(ticket.command.frames)

    def test_capture_denial_stops_before_planning_or_legacy_preflight(self):
        preflight = self.stub("skydive.engine.mission_preflight")
        ask = self.stub("skydive.frame_media.ask")
        capture = self.stub("skydive.direct.WindowVideo")
        for factory in (goals.mission, live_scope.live_goal):
            for planner in VISUAL:
                scope = factory(dict(goal=GOAL, planner=planner, frames=True))
                for info, expected in [(dict(READY, permission=False), "screen_recording_permission_required"),
                                       (dict(READY, fps=6), "build_native_first"),
                                       (dict(READY, format="RGB"), "build_native_first")]:
                    with self.subTest(profile=planner, result=expected), \
                            patch("skydive.video.availability", return_value=info) as probe:
                        result = engine.Engine().perform(scope)
                        self.assertFalse(result["ok"])
                        self.assertEqual(result["error"], expected)
                        probe.assert_called_once_with(sequence=True)
        preflight.assert_not_called()
        ask.assert_not_called()
        capture.assert_not_called()

    def test_accessibility_denial_blocks_granted_desktop_and_document_requests(self):
        self.stub("skydive.frame_media.ready", return_value=None)
        self.stub("skydive.engine.native", return_value={"accessibility": False})
        ask = self.stub("skydive.frame_media.ask")
        data = dict(goal=GOAL, planner="claude-personal", frames=True)
        for scope in (live_scope.live_goal(dict(data, windows=[WINDOW])),
                      live_scope.live_goal(dict(data, documents=True)), goals.mission(data)):
            self.assertEqual(engine.Engine().perform(scope)["error"], "accessibility_required")
        ask.assert_not_called()


@skipUnless(np is not None, "Optional RGB array support missing")
class DispatchTests(Offline):
    def setUp(self):
        super().setUp()
        self.stopped = Event()
        self.rgb = np.broadcast_to(np.arange(6, dtype=np.uint8)[:, None, None, None], (6, 480, 768, 3))
        self.send = {name: self.stub(f"skydive.{name}_media.ask", return_value=(DONE, "test-model"))
                     for name in ("codex", "claude", "grok", "ollama", "muse")}

    def test_transport_preserves_every_frame_and_exact_provider(self):
        for profile in VISUAL:
            with self.subTest(profile=profile):
                for send in self.send.values():
                    send.reset_mock()
                schema = {"type": "object"} if profile in LOCAL_VISUAL else None
                self.assertEqual(frame_media.ask(profile, GOAL, self.rgb, self.stopped, schema=schema),
                                 (DONE, "test-model"))
                expected = profile.split("-")[0]
                self.assertEqual([key for key, send in self.send.items() if send.called], [expected])
                send = self.send[expected]
                self.assertEqual(send.call_count, 1)
                self.assertIs(send.call_args.args[-3], self.rgb)
                self.assertEqual(send.call_args.args[-2:], (2, self.stopped))
                if expected == "claude":
                    self.assertEqual(send.call_args.args[0], profile)
                if expected == "ollama":
                    self.assertEqual(send.call_args.args[0], "qwen3-vl:2b-instruct")
                    self.assertEqual(send.call_args.kwargs["schema"], schema)
                if expected == "muse":
                    self.assertEqual(send.call_args.args[0], GOAL)
                    self.assertIs(send.call_args.kwargs["schema"], schema)

    def test_single_image_malformed_clip_and_cancellation_never_dispatch(self):
        for frames, rate in [(self.rgb[0], 2), (self.rgb[:1], 2), (self.rgb[..., 0], 2),
                             (self.rgb[:2].astype(float), 2), (self.rgb, 0), (self.rgb, float("nan")),
                             (self.rgb, True), (self.rgb, "2")]:
            with self.assertRaisesRegex(ValueError, "invalid_frames"):
                frame_media.ask("codex", GOAL, frames, self.stopped, fps=rate)
        self.stopped.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            frame_media.ask("codex", GOAL, self.rgb, self.stopped)
        for adapter in self.send.values():
            adapter.assert_not_called()

    def test_sequence_window_preserves_frame_order_and_converts_bgra_to_rgb(self):
        source = video.WindowVideo("browser", browser_pid=42, sequence=True)
        self.addCleanup(source.close)
        self.assertEqual((source.width, source.height, source.frames, source.fps), (768, 480, 6, 2))
        for i in range(8):
            source.samples.append(bytes([10, 20, i, 255]) * (768 * 480))
            source.count += 1
        pixels, through = source.clip(5, self.stopped)
        self.assertEqual(through, 8)
        self.assertEqual(pixels.shape, (6, 480, 768, 3))
        self.assertEqual(pixels.dtype, np.uint8)
        self.assertEqual(pixels[:, 0, 0].tolist(), [[i, 20, 10] for i in range(2, 8)])

    def test_adapter_refusal_is_not_retried_as_text_or_another_profile(self):
        for adapter in self.send.values():
            adapter.side_effect = ValueError("video_transport_unavailable")
        for profile in VISUAL:
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "video_transport_unavailable"):
                frame_media.ask(profile, GOAL, self.rgb, self.stopped)
        self.assertEqual({name: stub.call_count for name, stub in self.send.items()},
                         {"codex": len(CODEX), "claude": len(CLAUDE), "grok": 1, "ollama": 1, "muse": 1})

    def run_browser(self, responder):
        self.stub("skydive.frame_media.ready", return_value=None)
        self.stub("skydive.direct.encode", side_effect=AssertionError("unexpected MP4 fallback"))
        browser = self.stub("skydive.live.LiveBrowser").return_value
        browser.active = False
        browser.process_id.return_value = 42
        browser.bring_front.return_value = True

        def perform(action, **params):
            if action == "open":
                browser.active = True
            return dict(ok=True, snapshot="a" * 64, title="PRIVATE_TITLE",
                        elements=[dict(index=1, x=.2, y=.8, role="button", label="PRIVATE_LABEL",
                                       actions=["press"], href="PRIVATE_LINK", value="PRIVATE_TEXT")])

        browser.perform.side_effect = perform
        stream = Mock(width=768, height=480, fps=6, frames=6, count=0, done=Event())
        clock = self.stub("skydive.direct.monotonic", return_value=100.0)
        self.current_rgb = self.rgb[:2]

        def latest(after, stopped, *, since):
            self.assertGreater(100.1, since)
            clock.return_value = 100.1 + 1 / 6
            stream.count = 2
            return video.Segment(self.current_rgb, 1, 2, 100.1, clock.return_value)

        stream.latest.side_effect = latest
        source = self.stub("skydive.direct.WindowVideo", return_value=stream)
        self.stub("skydive.frame_media.ask", side_effect=responder)
        scope = live_scope.live_goal(dict(goal=GOAL, planner="codex", frames=True))
        result = engine.Engine().perform(scope)
        source.assert_called_once_with("browser", browser_pid=42, document=None, window=None, sequence=True,
                                       realtime=True)
        stream.close.assert_called_once()
        browser.close.assert_called_once()
        self.assertNotIn("PRIVATE_", json.dumps(result))
        return result

    def test_direct_live_turn_has_only_selected_sequence_and_control_geometry(self):
        def decide(profile, prompt, clip, stopped, **options):
            self.assertEqual(profile, "codex")
            self.assertNotIn("PRIVATE_", prompt)
            state = json.loads(prompt.splitlines()[-1])
            if not state["active"]:
                self.assertIsNone(clip)
                return '{"action":"open","site":0}', "confirmed-model"
            self.assertIs(clip, self.current_rgb)
            self.assertEqual(state["controls"], [dict(index=1, x=200, y=800, kind="button", actions=["click"])])
            self.assertEqual(state["video"]["frames"], 2)
            self.assertEqual(state["video"]["fps"], 6)
            self.assertEqual(options["fps"], 6)
            return DONE, "confirmed-model"

        result = self.run_browser(decide)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["transport"], "ordered-rgb")
        self.assertEqual(result["video_clips"], 1)
        self.assertEqual(result["model"], "confirmed-model")

    def test_refused_or_mismatched_visual_turn_aborts_without_fallback(self):
        for failure, expected in [(ValueError("video_transport_unavailable"), "video_transport_unavailable"),
                                  (ValueError("screen_recording_permission_required"),
                                   "screen_recording_permission_required"),
                                  (ValueError("login_required"), "login_required"),
                                  ((DONE, "different-model"), "model_not_confirmed"),
                                  ((DONE, ""), "model_not_confirmed")]:
            with self.subTest(error=expected):
                replies = iter([('{"action":"open","site":0}', "confirmed-model"), failure])

                def decide(profile, prompt, clip, stopped, **options):
                    response = next(replies)
                    if isinstance(response, Exception):
                        raise response
                    return response

                result = self.run_browser(decide)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"], expected)


@skipUnless(np is not None, "Optional RGB array support missing")
class MissionFrameTests(Offline):
    def setUp(self):
        super().setUp()
        self.stub("skydive.frame_media.ready", return_value=None)
        self.stub("skydive.engine.native", return_value=dict(ok=True, accessibility=True))
        self.stub("skydive.mission.Vision", side_effect=AssertionError("local analysis fallback"))
        self.stub("skydive.direct.encode", side_effect=AssertionError("unexpected MP4 encoding"))
        self.source = "https://example.org/topic"
        self.browser = self.stub("skydive.mission.Browser").return_value
        self.browser.process_id.return_value = 62
        self.browser.link_to.return_value = None
        self.browser.frame_article.return_value = {"up": False, "down": False}
        self.browser.perform.return_value = {"ok": True}
        self.browser.read_page.return_value = dict(ok=True, url=self.source, title="PRIVATE_TITLE",
                                                   heading="PRIVATE_HEADING", paragraphs=["PRIVATE_DOM"])
        self.workspace = self.stub("skydive.mission.Workspace").return_value
        self.workspace.files = {}
        self.file = Path("/synthetic/mission/Skydive-01234567.txt")
        self.workspace.verify.return_value = dict(ok=True, app="editor", file=self.file.name, verified=True)

        def note(text):
            self.workspace.files["note"] = self.file
            return self.workspace.verify.return_value

        self.workspace.write_note.side_effect = note
        self.packets = []
        self.streams = []

        def stream(app, **options):
            self.assertTrue(options["sequence"])
            current = Mock(width=768, height=480, frames=6, fps=2, count=0, done=Event())

            def fresh(*_):
                current.count += 6
                pixels = np.broadcast_to(np.uint8(len(self.packets)), (6, 480, 768, 3))
                self.packets.append(pixels)
                return pixels, current.count

            current.clip.side_effect = fresh
            self.streams.append(current)
            return current

        self.capture = self.stub("skydive.direct.WindowVideo", side_effect=stream)
        self.planning = self.stub("skydive.frame_media.ask")

    def execute(self, decisions, planner="claude-team"):
        choices = iter(decisions)
        self.states = []

        def decide(profile, prompt, frames, stopped, *, schema):
            self.assertEqual(profile, planner)
            self.assertNotIn("PRIVATE_", prompt)
            self.assertIs(frames, self.packets[-1] if self.packets else None)
            if planner == "ollama-vl":
                self.assertTrue(schema["anyOf"])
            else:
                self.assertIsNone(schema)
                self.states.append(json.loads(prompt.splitlines()[-1]))
            result = next(choices)
            if isinstance(result, Exception):
                raise result
            return json.dumps(result), "confirmed-test-model"

        self.planning.side_effect = decide
        scope = goals.mission(dict(goal=GOAL, planner=planner, frames=True,
                                   sources=[self.source], outputs=["note"]))
        receipt = engine.Engine().perform(scope)
        self.browser.close.assert_called_once()
        for stream in self.streams:
            self.assertGreaterEqual(stream.close.call_count, 1)
        self.assertEqual(receipt["transport"], "ordered-rgb")
        self.assertNotIn("PRIVATE_", str(receipt))
        return receipt

    def test_mission_watches_the_source_then_the_named_document(self):
        result = self.execute([dict(action="read", source=1),
                               dict(action="note", text="Synthetic note\nChecked content", remember="model fact"),
                               dict(action="finish", summary="확인했습니다.")])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["model"], "confirmed-test-model")
        self.assertEqual(result["verified"], ["note"])
        self.assertEqual([item["app"] for item in result["video"]], ["browser", "editor"])
        self.assertEqual([item["frames"] for item in result["video"]], [6, 6])
        first, second = self.capture.call_args_list
        self.assertEqual(first.kwargs["browser_pid"], 62)
        self.assertEqual(second.kwargs["document"], self.file.name)
        self.assertEqual(self.states[1]["read_sources"], {"1": {"viewed": True}})
        self.assertEqual(self.states[2]["observations"], ["model fact"])
        self.assertNotIn("model fact", str(result))

    def test_rejected_plan_requires_fresh_frames_and_media_denial_ends_mission(self):
        result = self.execute([dict(action="read", source=1), dict(action="note", text="short"),
                               ValueError("video_transport_unavailable")], planner="ollama-vl")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "video_transport_unavailable")
        self.assertEqual(self.planning.call_count, 3)
        self.assertEqual(len(self.packets), 2)
        self.assertIsNot(self.packets[0], self.packets[1])
        self.workspace.write_note.assert_not_called()
