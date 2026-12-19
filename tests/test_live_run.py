"""Offline direct-video tests. Synthetic packets, no apps, providers or captures."""
from base64 import b64decode
import json
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import live, live_scope, video
from skydive.acp import HELIUM, Session
from skydive.inbox import Inbox
from skydive.safety import Gate

GOAL = "선택한 창의 결과를 확인해 줘"
SITE = "https://example.org/demo"
ONE = dict(pid=21, window=31, bundle="org.example.First", name="First")
TWO = dict(pid=22, window=32, bundle="org.example.Second", name="Second")
CLIP = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x10mdat"
DONE = dict(action="finish", summary="관찰을 마쳤습니다.")


class ScopeTests(TestCase):
    def test_window_grants_are_local_only_and_immutable(self):
        gate = Gate()
        gate.ready()
        inbox = Inbox(gate, ["workspace"])
        command = dict(app="workspace", action="live", goal=GOAL, windows=[ONE.copy()], browser=False)
        for op, agent in [("submit", "test"), ("atlas", "atlas.skydive_task_1")]:
            reply = inbox.receive(dict(op=op, agent=agent, command=command))
            self.assertEqual(reply, {"ok": False, "error": "local_window_picker_required"})
        self.assertEqual(inbox.pending(), [])
        local = inbox.handle(dict(op="submit", agent="local", command=command))
        self.assertTrue(local["approval_required"])
        command["windows"][0]["pid"] = 123
        ticket, = inbox.pending()
        self.assertEqual(ticket.command.windows, (live_scope.window_info(ONE),))
        self.assertNotIn(ONE["bundle"], str(ticket.public()))
        gate.invalidate()
        self.assertFalse(inbox.claim(ticket))
        self.assertEqual(ticket.state, "cancelled")

    def test_browser_only_ipc_still_requires_review(self):
        gate = Gate()
        gate.ready()
        inbox = Inbox(gate, ["workspace"])
        cmd = dict(app="workspace", action="live", goal=GOAL, sites=[SITE])
        reply = inbox.receive(dict(op="submit", agent="client", command=cmd))
        self.assertTrue(reply["approval_required"])
        ticket, = inbox.pending()
        self.assertEqual(ticket.state, "pending")
        self.assertIn(SITE, ticket.command.describe())
        self.assertNotIn(GOAL, str(reply))

    def test_invalid_grants_and_identity_fields(self):
        invalid = [dict(planner="unregistered-model"), dict(limit=True), dict(limit=33),
                   dict(browser=False), dict(browser=False, sites=[SITE], documents=True),
                   dict(sites=[SITE, SITE]), dict(sites=["http://127.0.0.1/"]),
                   dict(windows=[ONE, ONE]), dict(approve=True)]
        for changes in [dict(pid=True), dict(window=0), dict(bundle="/private/path"),
                        dict(uid=2), dict(name="foo\nbar")]:
            invalid.append(dict(windows=[dict(ONE, **changes)]))
        for changes in invalid:
            with self.subTest(**changes), self.assertRaises(ValueError):
                live_scope.live_goal(dict(goal=GOAL, **changes))

    def test_action_parser_allows_only_one_safe_selector(self):
        allowed = ["click", "type", "scroll", "observe"]
        for raw in ['{"action":"click","index":1,"index":2}', '{"action":"shell"}',
                    '{"action":"observe","other":false}', '{"action":"click","x":2}',
                    '{"action":"click","index":1,"x":2,"y":3}',
                    '{"action":"type","index":1,"text":"password"}',
                    '{"action":"type","index":1,"text":"private@example.com"}']:
            with self.subTest(raw=raw), self.assertRaises(live.Fault):
                live.parse_action(raw, allowed)
        for options in [dict(index=True), dict(index=0), dict(index=101), dict(x=-1, y=2),
                        dict(x=1.0, y=2), dict(x=True, y=2), dict(x=1, y=1001)]:
            with self.subTest(options=options), self.assertRaises(live.Fault):
                live.select_control(options, True)
        self.assertEqual(live.select_control(dict(x=300, y=700), True), dict(x=.3, y=.7))
        self.assertEqual(live.select_control(dict(x=300, y=700), False), dict(x=300, y=700))
        self.assertEqual(live.select_control(dict(index=80), False), dict(index=80))
        with self.assertRaisesRegex(live.Fault, "invalid_index"):
            live.select_control(dict(index=81), False)


class LiveFlowTests(TestCase):
    def stub(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.engine = Mock(stopped=Event())
        self.planner = self.stub("skydive.live.Planner").return_value
        self.planner.model = HELIUM
        self.planner.settings = {"model": "gemini-helium", "thought_level": "xhigh"}
        self.planner.session.embedded = True
        self.planner.session.turns = 0
        self.browser = self.stub("skydive.live.LiveBrowser").return_value
        self.browser.active = False
        self.browser.bring_front.return_value = True
        self.browser.process_id.return_value = 88
        self.workspace = self.stub("skydive.live.Workspace")
        self.picker = self.stub("skydive.live.local_windows", return_value=[ONE, TWO])
        self.native = self.stub("skydive.live.native_action")
        self.streams, self.clips, self.states, self.progress = [], [], [], []
        self.source = self.stub("skydive.direct.WindowVideo", side_effect=self.open_stream)
        self.clock = self.stub("skydive.direct.monotonic", return_value=100.0)
        self.stub("skydive.direct.encode", side_effect=lambda data, *_, **kwargs: CLIP + data)
        for path in ["skydive.video.describe", "skydive.video.numeric_changes", "subprocess.Popen"]:
            self.stub(path, side_effect=AssertionError("unexpected caption, OCR or external process"))

        def act(action, *args, **kwargs):
            if action == "open":
                self.browser.active = True
            if action != "inspect":
                return {"ok": True}
            web = not args
            return dict(ok=True, title="NOT_FOR_PLANNER", caption="NOT_FOR_PLANNER", ocr="NOT_FOR_PLANNER",
                        snapshot=str(len(self.clips)) * 64, elements=[dict(
                            index=3, label="NOT_FOR_PLANNER", href="NOT_FOR_PLANNER",
                            role="textbox" if web else "AXButton", actions=["type"] if web else ["click"],
                            x=.25 if web else 250, y=.75 if web else 750)])

        self.browser.perform.side_effect = self.native.side_effect = act

    def open_stream(self, app, **opts):
        self.assertTrue(opts["hd"])
        self.assertTrue(opts["realtime"])
        stream = Mock(count=0, frames=9, width=1024, height=640, fps=6, done=Event())

        def capture(after, stopped, *, since):
            self.assertFalse(stopped.is_set())
            self.assertEqual(after, stream.count)
            self.clock.return_value += 2 / 6
            end = self.clock.return_value
            self.assertGreater(end - 1 / 6, since)
            stream.count += 2
            pixels = f"{app}:{len(self.clips)}".encode()
            self.clips.append(CLIP + pixels)
            return video.Segment(pixels, after + 1, stream.count, end - 1 / 6, end)

        stream.latest.side_effect = capture
        self.streams.append(stream)
        return stream

    def execute(self, choose, **permissions):
        def decide(prompt, *, video):
            self.assertNotIn("NOT_FOR_PLANNER", prompt)
            self.assertNotIn("org.example.", prompt)
            state = json.loads(prompt.splitlines()[-1])
            self.states.append(state)
            self.planner.session.turns += 1
            if state["active"] is not None:
                self.assertEqual(video, self.clips[-1])
                self.assertEqual(state["video"]["mime"], "video/mp4")
                self.assertEqual(state["video"]["frames"], 2)
                self.assertTrue(state["video"]["realtime"])
            else:
                self.assertIsNone(video)
            return json.dumps(choose(state), ensure_ascii=False)

        self.planner.session.ask.side_effect = decide
        scope = live_scope.live_goal(dict(goal=GOAL, **permissions))
        receipt = live.LiveRun(scope, self.engine, self.progress.append).run()
        for stream in self.streams:
            stream.close.assert_called_once()
        self.assertNotIn("NOT_FOR_PLANNER", json.dumps([receipt, self.progress]))
        return receipt

    def test_first_turn_contains_approved_window_and_no_site(self):
        result = self.execute(lambda _:DONE,windows=[ONE],browser=False,start_on_target=True)
        self.assertTrue(result["ok"],result)
        self.assertEqual(len(self.states),1)
        self.assertEqual(self.states[0]["active"],"w1")
        self.assertEqual(self.states[0]["video"]["app"],"w1")
        self.assertEqual([c.args[0] for c in self.native.call_args_list],["focus","inspect"])
        self.browser.perform.assert_not_called()

    def test_first_turn_contains_only_approved_site_and_never_practice(self):
        result = self.execute(lambda _: DONE, sites=[SITE],start_on_target=True)
        self.assertTrue(result["ok"],result)
        self.assertEqual(self.states[0]["active"],"browser")
        self.assertEqual(self.states[0]["video"]["app"],"browser")
        self.assertEqual(self.browser.perform.call_args_list[0].kwargs["text"],SITE)
        self.assertEqual(result["video_clips"],1)
        self.assertTrue(result["steps"][0]["initial"])

    def test_cannot_pick_arbitrary_or_missing_initial_target(self):
        for props in (dict(),dict(sites=[SITE,SITE+"/two"]),dict(windows=[ONE,TWO],browser=False),
                      dict(windows=[ONE],sites=[SITE]),dict(documents=True,browser=False)):
            with self.assertRaisesRegex(ValueError,"invalid_start_target"):
                live_scope.live_goal(dict(goal=GOAL,start_on_target=True,**props))
        self.assertFalse(self.planner.session.ask.called)

    def test_failed_target_open_never_calls_planner_blind(self):
        self.browser.perform.side_effect=None
        self.browser.perform.return_value={"ok":False,"error":"browser_unavailable"}
        result=self.execute(lambda _:DONE,sites=[SITE],start_on_target=True)
        self.assertEqual(result["error"],"browser_unavailable")
        self.planner.session.ask.assert_not_called()

    def test_browser_navigation_driven_by_visible_controls(self):
        def choose(state):
            if not state["active"]:
                self.assertNotIn("finish", state["allowed"])
                return dict(action="open", site=1)
            if state["previous"] == "open":
                item, = state["controls"]
                self.assertEqual(set(item), {"index", "kind", "actions", "x", "y"})
                return dict(action="type", x=item["x"], y=item["y"], text="blue")
            if state["previous"] == "type":
                return dict(action="scroll", direction="up")
            return DONE

        receipt = self.execute(choose, sites=[SITE])
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["video_clips"], 3)
        self.assertEqual([s["action"] for s in receipt["steps"]], ["open", "type", "scroll", "finish"])
        self.browser.perform.assert_any_call("open", text=SITE, agent=HELIUM)
        self.browser.perform.assert_any_call("type", agent=HELIUM, x=.25, y=.75, text="blue", snapshot="1"*64)
        self.browser.perform.assert_any_call("scroll", agent=HELIUM, delta=-530)
        self.assertEqual(self.source.call_args.kwargs["browser_pid"], 88)
        self.native.assert_not_called()
        self.workspace.assert_not_called()
        self.browser.close.assert_called_once()

    def test_native_switches_in_model_order_no_browser_or_document_prerequisite(self):
        def choose(state):
            self.assertNotIn("open", state["allowed"])
            self.assertNotIn("note", state["allowed"])
            if state["active"] is None:
                return dict(action="switch", target="w2")
            if state["previous"] == "click":
                return dict(action="switch", target="w1")
            if state["active"] == "w2":
                return dict(action="click", index=state["controls"][0]["index"])
            return DONE

        result = self.execute(choose, browser=False, windows=[ONE, TWO])
        self.assertTrue(result["ok"], result)
        first, second = map(live_scope.window_info, (ONE, TWO))
        self.native.assert_any_call("click", second, agent=HELIUM, index=3, snapshot="1"*64)
        self.assertEqual([c.kwargs["window"] for c in self.source.call_args_list], [second, first])
        self.assertEqual([v["app"] for v in result["video"]], ["w2", "w2", "w1"])
        self.browser.perform.assert_not_called()
        self.workspace.assert_not_called()

    def test_note_only_can_finish_on_first_observation_of_exact_new_file(self):
        workspace = self.workspace.return_value
        workspace.files = {}
        path = Path("/fictional/mission/Skydive-0123abab.txt")

        def create(text):
            workspace.files["note"] = path
            return {"ok": True}

        def choose(state):
            if state["active"] is None:
                self.assertNotIn("open", state["allowed"])
                return dict(action="note", text="Title\nBody")
            self.assertEqual(state["active"], "note")
            self.assertEqual(state["controls"], [])
            self.assertIn("note", state["verified"])
            self.assertIn("finish", state["allowed"])
            return DONE

        workspace.write_note.side_effect = create
        workspace.verify.return_value = dict(ok=True, file=path.name, verified=True)
        result = self.execute(choose, browser=False, documents=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["video_clips"], 1)
        self.assertEqual(result["artifacts"], {"note": "mission/" + path.name})
        self.assertEqual(self.source.call_args.kwargs["document"], path.name)
        self.engine._native.assert_not_called()
        self.native.assert_not_called()
        workspace.make_pdf.assert_not_called()
        workspace.reveal.assert_not_called()

    def test_illegal_url_window_and_document_never_dispatched(self):
        replies = iter([dict(action="open", site=2), dict(action="switch", target="w2"),
                        dict(action="note", text="forbidden")])
        result = self.execute(lambda _: next(replies), sites=[SITE], windows=[ONE])
        self.assertFalse(result["ok"])
        self.assertEqual([s["error"] for s in result["steps"]],
                         ["site_not_approved", "unapproved_target", "action_outside_scope"])
        self.native.assert_not_called()
        self.browser.perform.assert_not_called()
        self.workspace.assert_not_called()
        self.source.assert_not_called()

    def test_changed_window_identity_blocks_before_provider(self):
        self.picker.return_value = [dict(ONE, name="Changed")]
        result = self.execute(lambda _: DONE, windows=[ONE], browser=False)
        self.assertEqual(result["error"], "selected_window_changed")
        self.planner.__enter__.assert_not_called()
        self.source.assert_not_called()

    def test_missing_embedding_capability_prevents_progress(self):
        self.planner.session.embedded = False
        result = self.execute(lambda _: DONE)
        self.assertEqual(result["error"], "video_transport_unavailable")
        self.planner.session.ask.assert_not_called()
        self.source.assert_not_called()

    def test_stop_during_decision_discards_queued_click_and_releases_stream(self):
        def choose(state):
            if not state["active"]:
                return dict(action="switch", target="w1")
            self.engine.stopped.set()
            return dict(action="click", index=3)

        result = self.execute(choose, windows=[ONE], browser=False)
        self.assertEqual(result["error"], "cancelled")
        self.assertEqual([c.args[0] for c in self.native.call_args_list], ["focus", "inspect"])
        self.assertEqual(len(self.streams), 1)

    def test_pre_cancelled_run_has_no_effects(self):
        self.engine.stopped.set()
        result = self.execute(lambda _: DONE)
        self.assertEqual(result["error"], "cancelled")
        self.planner.__enter__.assert_not_called()
        self.source.assert_not_called()
        self.browser.perform.assert_not_called()


class ProcessAndTransportTests(TestCase):
    def test_invalid_browser_pid_and_stopped_or_denied_capture_do_not_spawn(self):
        with patch("skydive.video.subprocess.Popen") as spawn:
            for pid in (None, True, 0, 1, -1, "42"):
                with self.subTest(pid=pid), self.assertRaises(ValueError):
                    video.WindowVideo("browser", browser_pid=pid)
            source = video.WindowVideo("browser", browser_pid=22, hd=True)
            self.assertEqual(source.selector, ["--watch-browser", "22"])
            with patch("skydive.video.availability", return_value={"ok": False, "permission": False}):
                with self.assertRaisesRegex(RuntimeError, "screen_permission_required"):
                    source.start(Event())
            stop = Event()
            stop.set()
            info = dict(ok=True, permission=True, width=1024, height=640, fps=6, format="BGRA")
            with patch("skydive.video.availability", return_value=info):
                with self.assertRaisesRegex(RuntimeError, "cancelled"):
                    source.start(stop)
            spawn.assert_not_called()

    def test_native_process_receives_binding_not_display_label_or_provider_env(self):
        window = live_scope.window_info(ONE)
        source = video.WindowVideo("w1", window=window, hd=True)
        self.assertEqual(source.selector, ["--watch-window", "21", ONE["bundle"], "31"])
        response = Mock(returncode=0, stdout=b'{"action":"focus","ok":true}')
        with patch("skydive.live_scope.subprocess.run", return_value=response) as run:
            self.assertTrue(live_scope.native_action("focus", window)["ok"])
        argv = run.call_args.args[0]
        self.assertEqual(argv, [live_scope.HOST])
        params = run.call_args.kwargs
        self.assertEqual(json.loads(params["input"]), dict(action="focus", **window.binding()))
        self.assertNotIn("GEMINI_API_KEY", params["env"])

    def test_media_only_via_inline_mp4_when_model_and_capabilities_match(self):
        # Exercise the actual resource encoder without constructing a subprocess.
        session = Session.__new__(Session)
        session.sid = "synthetic"
        session.model, session.settings = HELIUM, {"model": "gemini-helium", "thought_level": "xhigh"}
        session.turns, session.embedded = 0, True

        def rpc(method, **kwargs):
            session.parts = ["ok"]
            return {"stopReason": "end_turn"}

        session.rpc = Mock(side_effect=rpc)
        self.assertEqual(session.ask("visual question", video=CLIP), "ok")
        blocks = session.rpc.call_args.kwargs["prompt"]
        self.assertEqual([b["type"] for b in blocks], ["text", "resource"])
        resource = blocks[1]["resource"]
        self.assertEqual(resource["mimeType"], "video/mp4")
        self.assertEqual(b64decode(resource["blob"]), CLIP)
        self.assertTrue(resource["uri"].startswith("memory:///"))
        with self.assertRaisesRegex(ValueError, "invalid_video"):
            session.ask("bad", video=b"image/png")
        session.embedded = False
        with self.assertRaisesRegex(ValueError, "video_transport_unavailable"):
            session.ask("bad", video=CLIP)
        session.rpc.assert_called_once()
