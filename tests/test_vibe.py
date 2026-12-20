"""Floating input regression tests. No GTK initialization, apps, devices or providers."""
from contextlib import ExitStack
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from queue import Queue
import sys
from threading import Event
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import vibe
from skydive.inbox import Inbox
from skydive.live_scope import live_goal
from skydive.safety import Gate
from skydive.steering import Steering


class PipeTests(TestCase):
    def test_permission_guidance_identifies_launch_context_without_granting(self):
        self.assertEqual(vibe.permission_hint(True,True,None),"")
        self.assertIn("터미널의 손쉬운 사용",vibe.permission_hint(False,True,"Apple_Terminal"))
        self.assertIn("실행 앱의 화면 기록",vibe.permission_hint(True,False,None))
        self.assertIn("설치 상태",vibe.permission_hint(None,False,None))
        self.assertEqual(vibe.event('{"op":"permissions"}'),dict(op="permissions"))
        with self.assertRaises(ValueError):
            vibe.event('{"op":"permissions","allow":true}')

    def test_only_explicit_panel_messages(self):
        choices = {profile["id"] for profile in vibe.CHOICES}
        self.assertNotIn("ollama", choices)
        self.assertTrue({"ollama-vl", "muse-glimmer-1.5"} <= choices)
        for obj in [dict(op="send", text="한글 초안\n두 번째 줄"), dict(op="screen", text=""),
                    dict(op="screen", text="화면 확인"), dict(op="select", model="codex"),
                    dict(op="select", model="muse-glimmer-1.5"), dict(op="select", model="ollama-vl"),
                    *(dict(op=op) for op in ("ready", "details", "mic", "stop", "hide", "quit"))]:
            self.assertEqual(vibe.event(json.dumps(obj).encode()), obj)

    def test_no_approval_action_voice_injection_or_hidden_parameters(self):
        for obj in [None, [], {}, {"op": 3}, {"op": "approve"}, {"op": "click", "index": 2},
                    dict(op="send", text=" "), dict(op="screen", text=None),
                    dict(op="screen", text=" " * 1001), dict(op="screen", text="\r"),
                    dict(op="send", text="x" * 1001), dict(op="send", text="abc\x00"),
                    dict(op="screen", text="요청", approve=True), dict(op="select", model="unknown"),
                    dict(op="select", model=[]), dict(op="select", model="ollama"), dict(op="mic", text="not dictated"),
                    dict(op="draft", text="forged"), dict(op="stop", session="other")]:
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                vibe.event(json.dumps(obj))
        for line in [b'{', b'{"op":"stop","op":"ready"}', b'{"op":"hide"}\n{"op":"mic"}']:
            with self.assertRaises(ValueError):
                vibe.event(line)

    def test_text_only_profile_routing_no_media_and_bounded_history(self):
        previous = [(str(i), "answer") for i in range(7)]
        with patch("skydive.decisions.Planner") as planner, patch.object(vibe.frame_media, "ask") as frames, \
                patch("skydive.ollama_media._post") as local:
            planner.return_value.__enter__.return_value.session.ask.return_value = " 제미나이 "
            frames.return_value = ("response", "confirmed")
            self.assertEqual(vibe.reply("gemini-first", previous, "질문", Event()), "제미나이")
            for profile in ("codex", "ollama-vl", "muse-glimmer-1.5"):
                self.assertEqual(vibe.reply(profile, previous, "질문", Event()), "response")
                self.assertEqual(frames.call_args.args[0], profile)
                self.assertIsNone(frames.call_args.args[2])
            planner.assert_called_once()
            self.assertEqual(frames.call_count, 3)
            state = json.loads(frames.call_args.args[1].splitlines()[-1])
            self.assertEqual(state["previous"], [list(turn) for turn in previous[-4:]])
            self.assertEqual(state["user"], "질문")
            local.assert_not_called()

    def test_no_unconfirmed_model_empty_reply_or_late_submission(self):
        with patch.object(vibe.frame_media, "ask") as ask:
            stopped = Event()
            for key in ("unknown", "local", "ollama"):
                with self.assertRaisesRegex(ValueError, "invalid_request"):
                    vibe.reply(key, [], "질문", stopped)
            ask.assert_not_called()
            ask.return_value = ("text", "")
            with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                vibe.reply("codex", [], "질문", stopped)
            ask.return_value = (" ", "confirmed")
            with self.assertRaisesRegex(ValueError, "empty_answer"):
                vibe.reply("codex", [], "질문", stopped)
            ask.side_effect = lambda *_: stopped.set() or ("late", "confirmed")
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "cancelled"):
                    vibe.reply("codex", [], "질문", stopped)
            self.assertEqual(ask.call_count, 3)


class ComposerTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target in ("subprocess.Popen", "socket.socket.connect", "skydive.drivers.query",
                       "skydive.voice.Recorder", "skydive.engine.Engine.perform"):
            stack.enter_context(patch(target, side_effect=AssertionError(target)))
        # Load only the bridge methods against inert stand-ins. The real GTK
        # module is neither imported nor initialized, even if it is installed.
        gi, repo = ModuleType("gi"), ModuleType("gi.repository")
        gi.repository = repo
        gi.require_version = Mock()
        repo.GLib = SimpleNamespace(idle_add=lambda fn, *args: fn(*args))
        repo.Gdk = repo.Gio = Mock()
        repo.Gtk = SimpleNamespace(Dialog=object, Application=object, Window=object,
                                   ResponseType=SimpleNamespace(OK=1, CANCEL=0, DELETE_EVENT=-4))
        stack.enter_context(patch.dict(sys.modules, {
            "gi": gi, "gi.repository": repo,
            "skydive.composer": SimpleNamespace(Composer=object, HangulEntry=object),
            "skydive.live_desk": SimpleNamespace(LiveDesk=object, ERRORS={}),
        }))
        spec = spec_from_file_location("skydive._offline_bridge", Path(vibe.__file__).with_name("bridge.py"))
        self.ui = module_from_spec(spec)
        spec.loader.exec_module(self.ui)
        self.pending = []

        def deferred(*, target, **options):
            return SimpleNamespace(start=lambda: self.pending.append(target))

        stack.enter_context(patch.object(vibe, "Thread", side_effect=deferred))
        self.reply = stack.enter_context(patch.object(vibe, "reply", return_value="답변"))
        self.listeners = stack.enter_context(patch.object(vibe.listening, "Listener",
                                                        side_effect=lambda callback: Mock(callback=callback)))
        gate = Gate()
        gate.ready()
        desk = self.desk = Mock(gate=gate, inbox=Inbox(gate, ["workspace", "calculator"]),
                                running=None, preparing=False, dialog=None, current=None, jobs=Queue(),
                                audio={}, local_names={}, listen_jobs=set(), video_stop=None)
        desk.shortcut_state.return_value = {}
        desk.live_desk.active = False
        desk.live_desk.listener = None
        desk.headline.get_text.return_value = "실행 중"
        desk.model.get_active_id.return_value = "codex"
        desk.model.set_active_id.side_effect = lambda key: setattr(desk.model.get_active_id, "return_value", key)
        desk.prepared.side_effect = lambda *args: self.ui.Bridge.prepared(desk, *args)
        desk.approve.side_effect = lambda **kw: self.ui.Bridge.approve(desk,**kw)
        desk.from_bar.side_effect = lambda value: self.ui.Bridge.from_bar(desk, value)

        def choose(number):
            desk.current = next(item for item in desk.inbox.pending() if item.number == int(number))

        desk.select.set_active_id.side_effect = choose
        self.dialog = Mock()
        self.dialog.goal.committed.return_value = "문서 보기"
        self.dialog.proposal.return_value = live_goal(dict(goal="문서 보기", planner="codex",
                                                           sites=["https://example.org/"]))
        self.panel = desk.bar = vibe.Vibe(desk)
        self.addCleanup(self.panel.close)
        self.send("ready")
        self.packets()

    def send(self, op, **fields):
        raw = json.dumps(dict(op=op, **fields))
        with patch.object(self.ui, "LiveDialog", return_value=self.dialog):
            self.panel.receive(vibe.event(raw))

    def finish_chat(self):
        with patch.object(self.ui, "LiveDialog", return_value=self.dialog):
            self.pending.pop(0)()

    def packets(self):
        packets = []
        while not self.panel.updates.empty():
            raw = self.panel.updates.get_nowait()
            if raw is not None:
                packets.append(json.loads(raw))
        return packets

    def enable_auto(self):
        with patch.object(vibe.automatic,"HOST") as host:
            host.is_file.return_value=True
            self.send("auto",model="codex")
        self.assertTrue(self.packets()[-1]["automatic"])
        return self.panel.session

    def test_vision_preparation_requires_local_automatic_muse_session(self):
        self.send("warm_muse")
        self.assertIsNone(self.panel.session)
        self.enable_auto()
        with patch.object(vibe.automatic.DesktopSession, "warm_muse",return_value=True) as warm:
            self.send("warm_muse")
            warm.assert_not_called()
            self.send("manual")
            self.send("select",model="muse-glimmer-1.5")
            with patch.object(vibe.automatic,"HOST") as host:
                host.is_file.return_value=True
                self.send("auto",model="muse-glimmer-1.5")
            session=self.panel.session
            self.send("mic")
            self.send("warm_muse")
            warm.assert_not_called()
            self.send("mic")
            self.send("warm_muse")
            warm.assert_called_once()
            self.assertIs(self.panel.session,session)
            self.assertFalse(self.pending)
        with self.assertRaises(ValueError):
            vibe.event(json.dumps(dict(op="warm_muse",model="codex",prompt="extra")))

    def test_continuous_watch_only_in_local_auto_mode_and_no_implicit_mic(self):
        self.send("watch",text="MuJoCo 관찰만")
        self.desk.approve.assert_not_called()
        self.enable_auto()
        with patch.object(vibe.automatic,"current_window",return_value=None):
            self.send("watch",text="MuJoCo 관찰만")
        self.assertEqual(self.desk.running.command.goal,"연속 관찰 MuJoCo 관찰만")
        self.assertFalse(self.desk.listen_jobs)
        self.listeners.assert_not_called()
        with self.assertRaises(ValueError):
            vibe.event(json.dumps(dict(op="watch",text="MuJoCo",authorize=True)))

    def test_current_watch_needs_no_application_name_or_audio_permission(self):
        self.enable_auto()
        with patch.object(vibe.automatic,"current_window",return_value=None):
            self.send("watch",text="무엇이 바뀌는지 알려줘")
        self.assertEqual(self.desk.running.command.goal,"연속 관찰 무엇이 바뀌는지 알려줘")
        self.assertFalse(self.desk.listen_jobs)
        self.listeners.assert_not_called()

    def test_repeat_stop_cannot_resume_or_restore_previous_authority(self):
        job = self.enable_auto()
        def stop():
            self.panel.cancel()
            self.desk.gate.invalidate()
        self.desk.stop.side_effect = stop
        self.desk.toggle.side_effect = self.desk.gate.ready
        self.send("stop")
        self.send("stop")
        self.assertIsNone(self.desk.gate.snapshot())
        self.desk.stop.assert_called_once()
        self.desk.toggle.assert_not_called()
        self.assertTrue(job.revoked.is_set())
        self.desk.preparing=True
        self.send("resume")
        self.desk.toggle.assert_not_called()
        self.desk.preparing=False
        self.send("resume")
        self.send("resume")
        self.desk.toggle.assert_called_once()
        self.assertIsNotNone(self.desk.gate.snapshot())
        self.assertIsNone(self.panel.session)
        self.listeners.assert_not_called()
        self.desk.approve.assert_not_called()

    def test_local_voice_choice_and_hotkeys_are_strict_and_inert(self):
        for obj in (dict(op="language",language="fr"),dict(op="hotkeys",preset="custom"),
                    dict(op="hotkeys",preset="off",key="q"),dict(op="resume",text="old"),
                    dict(op="reopen",grant=True),dict(op="warm",model="unsafe")):
            with self.assertRaises(ValueError):
                vibe.event(json.dumps(obj))
        self.send("language",language="en")
        self.assertEqual(self.packets()[-1]["speechLanguage"],"en")
        self.send("hotkeys",preset="off")
        self.desk.set_hotkeys.assert_called_once_with("off")
        self.send("reopen")
        self.desk.present_prompt.assert_called_once()
        self.assertIsNone(self.panel.session)
        self.listeners.assert_not_called()
        self.listeners.side_effect=lambda callback, language: Mock(callback=callback,language=language)
        self.send("mic")
        self.assertEqual(self.panel.recorder.language,"en")
        self.send("language",language="ko")
        self.assertEqual(self.panel.language,"en")
        self.send("mic")
        self.send("language",language="ko")
        self.assertEqual(self.panel.language,"ko")

    def test_title_bar_close_does_not_reopen_a_second_window(self):
        self.send("screen", text="이전 초안")
        self.dialog.goal._marked = False
        self.dialog.goal.committed.return_value = "수정한 초안"
        self.packets()
        self.ui.Bridge.submit_mission(self.desk, self.dialog, self.ui.Gtk.ResponseType.DELETE_EVENT)
        self.assertEqual(self.packets(), [dict(op="recover", text="수정한 초안", original="이전 초안")])
        self.assertIsNone(self.desk.dialog)
        self.assertFalse(self.desk.inbox.pending())
        self.assertTrue(self.ui.Bridge.close_desk(self.desk))
        self.desk.window.hide.assert_called()
        self.desk.recorder.terminate.assert_called_once()
        self.assertEqual(self.packets(), [dict(op="hide")])

    def test_bar_reopen_preserves_local_edits_but_discards_pending_grants(self):
        self.send("screen", text="원래 초안")
        self.dialog.goal._marked=False
        self.dialog.goal.committed.return_value="새 초안"
        self.desk.shutting_down=False
        self.dialog.response.side_effect=lambda status: self.ui.Bridge.submit_mission(self.desk, self.dialog, status)
        self.packets()
        self.ui.Bridge.present_prompt(self.desk)
        self.assertIsNone(self.desk.dialog)
        self.assertEqual(self.packets(),[dict(op="recover",text="새 초안",original="원래 초안"),dict(op="show")])
        self.assertFalse(self.desk.inbox.pending())
        self.desk.approve.assert_not_called()
        self.listeners.assert_not_called()

    def test_reopen_during_start_and_shutdown(self):
        self.desk.shutting_down=False
        self.panel.started=False
        self.ui.Bridge.present_prompt(self.desk)
        self.assertTrue(self.panel.show_on_ready)
        self.send("ready")
        self.assertEqual(self.packets()[-1],dict(op="show"))
        self.desk.shutting_down=True
        self.assertFalse(self.ui.Bridge.receive(self.desk,{"op":"show"})["ok"])
        self.assertEqual(self.packets(),[])

    def test_account_only_change_clears_session_but_cannot_steal_the_mic(self):
        self.send("select",model="gemini-first")
        with patch.object(vibe.automatic,"HOST") as host:
            host.is_file.return_value=True
            self.send("auto",model="gemini-first")
        session=self.panel.session
        self.panel.history.append(("first draft","first reply"))
        self.panel.answer="sensitive answer"
        self.send("mic")
        self.send("select",model="gemini-second")
        self.assertIs(self.panel.session,session)
        self.assertEqual(self.panel.profile,"gemini-first")
        self.send("mic")
        self.send("select",model="gemini-second")
        self.assertEqual(self.panel.profile,"gemini-second")
        self.assertTrue(session.revoked.is_set())
        self.assertFalse(self.panel.session)
        self.assertFalse(self.panel.history)
        self.assertFalse(self.panel.answer)
        self.assertIs(self.desk.jobs.get_nowait(),session)

    def test_auto_approval_is_bound_to_selected_profile(self):
        self.send("auto",model="grok")
        self.assertIsNone(self.panel.session)
        session=self.enable_auto()
        self.send("select",model="claude-team")
        self.assertTrue(session.revoked.is_set())
        self.assertIs(self.desk.jobs.get_nowait(),session)
        self.assertIsNone(self.panel.session)

    def test_auto_local_only_exact_ticket_cannot_approve_an_external_lookalike(self):
        session=self.enable_auto()
        command=session.prepare("현재 페이지 확인")
        self.desk.inbox.receive(dict(op="submit",agent="local",command=command.wire()))
        remote,=self.desk.inbox.pending()
        self.desk.current=remote
        with patch.object(vibe.automatic,"current_window",return_value=None):
            self.send("send",text=command.goal)
        job=self.desk.jobs.get_nowait()
        self.assertIs(job[-1],session)
        self.assertIsNot(job[0],remote)
        self.assertEqual(remote.state,"pending")
        self.assertEqual(job[0].state,"running")
        self.assertTrue(self.desk.running is job[0])
        self.desk.from_bar.assert_not_called()
        self.reply.assert_not_called()

    def test_auto_voice_transfers_original_listener_to_exact_live_ticket(self):
        session=self.enable_auto()
        self.send("mic")
        listener=self.panel.recorder

        def adopt(ticket, *, listen, listener):
            self.assertTrue(listen)
            self.assertIs(ticket, self.desk.running)
            self.assertIsNone(self.panel.recorder)
            listener.hold.assert_called_once()
            self.desk.live_desk.listener = listener
            return True

        self.desk.live_desk.start.side_effect = adopt
        with patch.object(vibe.automatic,"current_window",return_value=None):
            listener.callback("text","지금 보이는 앱을 확인해 줘")
        listener.stop.assert_not_called()
        listener.start.assert_called_once()
        self.listeners.assert_called_once()
        self.assertIsNone(self.panel.recorder)
        self.assertIs(self.desk.live_desk.listener,listener)
        job = self.desk.jobs.get_nowait()
        self.assertIs(job[-1],session)
        self.assertIs(job[0], self.desk.running)
        self.desk.live_desk.start.assert_called_once_with(self.desk.running,listen=True,listener=listener)
        self.panel.speech(listener, "text", "늦은 원본 콜백")
        self.assertTrue(self.desk.jobs.empty())
        self.assertFalse(any(p["op"]=="draft" for p in self.packets()))
        self.assertFalse(self.pending)

    def test_auto_holds_before_idle_then_drops_stale_result_on_manual_switch(self):
        self.enable_auto()
        self.send("mic")
        listener = self.panel.recorder
        queued = []
        self.panel.idle = lambda callback, *args: queued.append((callback, args))
        listener.callback("text", "현재 창 관찰")
        listener.hold.assert_called_once()
        self.desk.approve.assert_not_called()
        self.send("manual")
        for callback, args in queued:
            callback(*args)
        listener.stop.assert_called_once()
        self.desk.live_desk.start.assert_not_called()
        self.desk.approve.assert_not_called()

    def test_refused_voice_launch_stops_listener_and_keeps_draft(self):
        session = self.enable_auto()
        self.send("mic")
        listener = self.panel.recorder
        with patch.object(session, "pin", side_effect=ValueError("not available")):
            listener.callback("text", "보존할 요청")
        listener.stop.assert_called_once()
        self.assertIsNone(self.panel.recorder)
        self.assertTrue(self.desk.jobs.empty())
        self.desk.live_desk.start.assert_not_called()
        self.assertIn(dict(op="draft", text="보존할 요청"), self.packets())

    def test_failed_warm_handoff_never_enqueues_work_or_reopens_microphone(self):
        self.enable_auto()
        self.send("mic")
        listener = self.panel.recorder
        self.desk.live_desk.start.return_value = False

        def finish(ticket, receipt):
            self.desk.inbox.complete(ticket, receipt)
            self.desk.running = None

        self.desk.finish.side_effect = finish
        with patch.object(vibe.automatic, "current_window", return_value=None):
            listener.callback("text", "작업 시작")
        self.desk.finish.assert_called_once()
        self.assertEqual(self.desk.finish.call_args.args[1]["error"], "microphone_unavailable")
        self.assertTrue(self.desk.jobs.empty())
        self.assertFalse(self.desk.listen_jobs)
        self.listeners.assert_called_once()
        listener.stop.assert_called_once()

    def test_warm_listener_is_not_accepted_for_a_different_approval(self):
        session = self.enable_auto()
        cmd = session.prepare("현재 창 확인")
        self.desk.inbox.receive(dict(op="submit", agent="local", command=cmd.wire()))
        item, = self.desk.inbox.pending()
        self.desk.current = item
        self.ui.Bridge.approve(self.desk, listener=Mock())
        self.ui.Bridge.approve(self.desk, automatic_session=session, exact=item, listener=Mock())
        self.assertEqual(item.state, "pending")
        self.assertTrue(self.desk.jobs.empty())
        self.desk.live_desk.start.assert_not_called()

    def test_auto_stops_before_late_recognizer_reply(self):
        session=self.enable_auto()
        self.send("mic")
        listener=self.panel.recorder
        self.send("manual")
        listener.callback("text","새 지시")
        self.assertTrue(session.revoked.is_set())
        self.desk.approve.assert_not_called()
        self.assertFalse(self.desk.inbox.pending())

    def test_cannot_grant_auto_with_extra_parameters(self):
        for body in [{"op":"auto"},{"op":"auto","model":"local"},{"op":"auto","model":"ollama"},
                     {"op":"auto","model":"codex","text":"x"},{"op":"manual","model":"codex"}]:
            with self.assertRaises(ValueError):
                vibe.event(json.dumps(body))

    def test_idle_send_keeps_four_turns_and_model_change_erases_context(self):
        for i in range(6):
            self.send("send", text=f"질문 {i}")
            self.finish_chat()
            self.assertEqual(self.reply.call_args.args[1], [(f"질문 {n}", "답변")
                                                            for n in range(max(0, i-4), i)])
            self.packets()
        self.assertEqual(len(self.panel.history), 4)
        self.send("select", model="claude-team")
        self.assertEqual(self.panel.history, [])
        self.assertEqual(self.panel.answer, "")
        self.send("send", text="새 모델")
        self.finish_chat()
        self.assertEqual(self.reply.call_args.args[:3], ("claude-team", [], "새 모델"))
        self.desk.from_bar.assert_not_called()
        self.desk.approve.assert_not_called()

    def test_screen_and_address_prompt_for_scope_before_any_queue_or_execution(self):
        for op, value in (("screen", ""), ("send", "https://example.org/ 읽어 줘")):
            with self.subTest(op=op):
                self.send(op, text=value)
                self.assertIs(self.desk.dialog, self.dialog)
                self.assertEqual(self.dialog.bar_original, value)
                self.assertEqual(self.desk.inbox.pending(), [])
                self.assertTrue(self.desk.jobs.empty())
                self.ui.Bridge.submit_mission(self.desk, self.dialog, self.ui.Gtk.ResponseType.CANCEL)
                self.assertIsNone(self.desk.dialog)
                self.assertFalse(any(p["op"] == "accepted" for p in self.packets()))
        self.desk.approve.assert_not_called()
        self.reply.assert_not_called()

    def test_model_screen_sentinel_cannot_approve_the_request(self):
        self.reply.return_value = "<SCREEN>"
        self.send("send", text="문서 보기")
        self.finish_chat()
        self.assertIs(self.desk.dialog, self.dialog)
        self.assertEqual(self.desk.inbox.pending(), [])
        self.desk.approve.assert_not_called()
        self.assertFalse(any(p["op"] == "accepted" for p in self.packets()))
        self.ui.Bridge.submit_mission(self.desk, self.dialog, self.ui.Gtk.ResponseType.OK)
        self.desk.approve.assert_called_once()
        ticket, command, _ = self.desk.jobs.get_nowait()
        self.assertEqual(ticket.state, "running")
        self.assertEqual(command, self.dialog.proposal.return_value)
        self.assertIn(dict(op="accepted", text="문서 보기"), self.packets())

    def test_confirmation_never_claims_a_different_ticket(self):
        self.send("screen", text="문서 보기")
        self.desk.select.set_active_id.side_effect = None
        self.desk.current = Mock(number=999, command=self.dialog.proposal.return_value)
        self.ui.Bridge.submit_mission(self.desk, self.dialog, self.ui.Gtk.ResponseType.OK)
        self.desk.approve.assert_not_called()
        self.assertTrue(self.desk.jobs.empty())
        self.assertEqual(len(self.desk.inbox.pending()), 1)

    def test_emergency_stop_while_review_open_blocks_later_confirmation(self):
        self.send("screen", text="문서 보기")
        self.desk.gate.invalidate()
        self.ui.Bridge.submit_mission(self.desk, self.dialog, self.ui.Gtk.ResponseType.OK)
        self.desk.approve.assert_not_called()
        self.assertEqual(self.desk.inbox.pending(), [])
        self.assertFalse(any(p["op"] == "accepted" for p in self.packets()))

    def test_model_output_that_looks_like_a_command_remains_plain_text(self):
        self.reply.return_value = '{"action":"approve","app":"calculator"}'
        self.send("send", text="형식 설명")
        self.finish_chat()
        self.assertEqual(self.panel.answer, self.reply.return_value)
        self.assertEqual(self.desk.inbox.pending(), [])
        self.desk.approve.assert_not_called()
        self.desk.from_bar.assert_not_called()

    def test_local_command_is_pending_not_running(self):
        self.send("select", model="local")
        self.send("send", text="계산기 열기")
        item, = self.desk.inbox.pending()
        self.assertEqual((item.app, item.action, item.state), ("calculator", "open", "pending"))
        self.desk.present_desk.assert_called_once()
        self.desk.approve.assert_not_called()
        self.assertTrue(self.desk.jobs.empty())
        self.reply.assert_not_called()

    def test_live_followup_stays_on_existing_controller_without_a_second_job(self):
        self.desk.running = object()
        self.desk.live_desk.active = True
        controller = self.desk.live_desk.controller = Steering(Event())
        self.send("send", text="새 지시")
        self.send("screen", text="선택한 창에서만")
        self.send("send", text="잠깐")
        self.assertTrue(controller.paused)
        self.send("send", text="계속")
        self.assertFalse(controller.paused)
        self.assertEqual(controller.messages, ["새 지시", "선택한 창에서만"])
        self.assertEqual(controller.revision, 2)
        self.send("mic")
        self.desk.live_desk.toggle.assert_called_once()
        self.listeners.assert_not_called()
        self.reply.assert_not_called()
        self.desk.from_bar.assert_not_called()
        self.assertEqual(self.desk.inbox.pending(), [])

    def test_cancelled_or_wrong_model_responses_never_replace_a_new_turn(self):
        self.send("send", text="old")
        old = self.panel.chat
        self.send("stop")
        self.assertTrue(old.is_set())
        self.send("send", text="new")
        new = self.panel.chat
        self.reply.return_value = "<SCREEN>"
        self.finish_chat()
        self.assertIs(self.panel.chat, new)
        self.desk.from_bar.assert_not_called()
        self.desk.model.get_active_id.return_value = "grok"
        self.finish_chat()
        self.desk.from_bar.assert_not_called()
        self.assertEqual(self.panel.history, [])
        self.assertFalse(any(p["op"] == "accepted" for p in self.packets()))

    def test_failed_chat_preserves_original_input(self):
        self.reply.side_effect = ValueError("unexpected diagnostic")
        self.send("send", text="지우면 안 됨")
        self.finish_chat()
        self.assertIsNone(self.panel.chat)
        self.assertEqual(self.panel.history, [])
        self.assertFalse(any(p["op"] == "accepted" for p in self.packets()))
        self.assertNotIn("unexpected diagnostic", self.panel.note)

    def test_close_is_idempotent_and_discards_delayed_ui_events(self):
        self.send("send", text="답변 전에 닫기")
        token = self.panel.chat
        self.panel.close()
        self.panel.close()
        self.assertTrue(token.is_set())
        self.reply.return_value = "<SCREEN>"
        self.finish_chat()
        self.send("mic")
        self.desk.from_bar.assert_not_called()
        self.listeners.assert_not_called()
        self.assertEqual(self.panel.history, [])

    def test_status_exposes_preparing_ready_and_speech_without_a_transcript(self):
        self.send("mic")
        listener=self.panel.recorder
        self.assertIn("준비 중",self.packets()[-1]["status"])
        listener.callback("ready","")
        self.assertIn("듣는 중",self.packets()[-1]["status"])
        listener.callback("speech_start","")
        self.assertIn("음성 인식 중",self.packets()[-1]["status"])
        self.send("mic")
        self.assertFalse(self.packets()[-1]["listening"])
        self.assertEqual(self.panel.note,"")
        self.reply.assert_not_called()

    def test_only_current_voice_callback_can_supply_one_unsent_draft(self):
        self.send("mic")
        old = self.panel.recorder
        self.send("mic")
        old.stop.assert_called_once()
        self.send("mic")
        latest = self.panel.recorder
        old.callback("text", "오래된 음성")
        latest.callback("text", "새로운 음성")
        latest.callback("text", "두 번째 음성")
        drafts = [p for p in self.packets() if p["op"] == "draft"]
        self.assertEqual(drafts, [dict(op="draft", text="새로운 음성")])
        self.assertIsNone(self.panel.recorder)
        latest.stop.assert_called_once()
        self.assertEqual(self.pending, [])
        self.assertTrue(self.desk.jobs.empty())
        self.reply.assert_not_called()

    def test_disarmed_window_and_busy_desk_decline_new_work(self):
        for state in ("disarmed", "preparing", "dialog", "running"):
            self.desk.gate.ready()
            self.desk.preparing = state == "preparing"
            self.desk.dialog = self.dialog if state == "dialog" else None
            self.desk.running = object() if state == "running" else None
            if state == "disarmed":
                self.desk.gate.invalidate()
            self.send("mic")
            self.send("send", text="무시")
            self.send("screen", text="무시")
        self.assertEqual(self.pending, [])
        self.listeners.assert_not_called()
        self.desk.from_bar.assert_not_called()
        self.desk.approve.assert_not_called()
