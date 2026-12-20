"""Steering through real, unmapped GTK widgets and a synthetic microphone boundary."""
from contextlib import ExitStack
from importlib.util import find_spec, module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from threading import Event, Lock
from time import monotonic, sleep
from types import ModuleType, SimpleNamespace
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import Mock, patch


class WarmListenerTests(TestCase):
    """Exercise the listener ownership boundary without importing GTK or opening a device."""

    def setUp(self):
        from skydive import listening
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("no devices or processes")))
        self.events = []
        gi, repo = ModuleType("gi"), ModuleType("gi.repository")
        gi.require_version = Mock()
        gi.repository = repo
        repo.GdkPixbuf = repo.Gtk = Mock()
        repo.GLib = SimpleNamespace(idle_add=lambda f, *args: self.events.append((f, args)),
                                    timeout_add=Mock(return_value=1), source_remove=Mock())
        stack.enter_context(patch.dict(sys.modules, {"gi": gi, "gi.repository": repo}))
        path = Path(listening.__file__).with_name("live_desk.py")
        spec = spec_from_file_location("skydive._warm_live_desk", path)
        ui = module_from_spec(spec)
        spec.loader.exec_module(ui)
        self.desk = object.__new__(ui.LiveDesk)
        self.desk.owner = Mock()
        self.desk.owner.engine.stopped = Event()
        self.desk.lock = Lock()
        self.desk.listener = self.desk.controller = None
        for key in ("panel", "samples", "voice", "feedback", "hold", "image"):
            setattr(self.desk, key, Mock())
        self.listener = listening.Listener(Mock())
        self.listener.start = Mock(side_effect=AssertionError("listener restarted"))
        self.addCleanup(self.listener.stop)
        self.listener._emit("ready")
        self.listener._emit("speech_start")
        self.listener._emit("text", "원래 작업")
        self.assertTrue(self.listener.hold())
        self.new = stack.enter_context(patch.object(listening, "Listener",
                                                     side_effect=AssertionError("unexpected new listener")))

    def test_warm_handoff_replays_pending_events_before_first_step(self):
        self.listener._emit("speech_start")
        self.listener._emit("text", "첫 추가 지시")
        self.listener._emit("speech_start")
        self.assertTrue(self.desk.start(Mock(), listen=True, listener=self.listener))
        self.assertIs(self.desk.listener, self.listener)
        controller = self.desk.controller
        self.assertEqual(controller.messages, ["첫 추가 지시"])
        self.assertEqual(controller.pending, 1)
        self.listener._emit("text", "두 번째 지시")
        self.assertEqual(controller.received, 2)
        self.assertEqual(controller.pending, 0)
        self.desk.stop_audio()
        self.listener._emit("text", "늦은 문장")
        for callback, args in self.events:
            callback(*args)
        self.assertIsNone(self.desk.listener)
        self.assertEqual(controller.messages, ["첫 추가 지시", "두 번째 지시"])
        self.new.assert_not_called()

    def test_dead_listener_does_not_grant_a_new_microphone_session(self):
        self.listener.stop()
        self.assertFalse(self.desk.start(Mock(), listen=True, listener=self.listener))
        self.assertIsNone(self.desk.listener)
        self.assertEqual(self.desk.controller.pending, 0)
        self.new.assert_not_called()

    def test_idle_extension_is_bound_to_one_live_owner_and_revoked_on_hide(self):
        ticket = self.desk.owner.running = Mock()
        self.assertTrue(self.desk.start(ticket, listen=True, listener=self.listener))
        self.assertTrue(self.listener._active_job())
        self.desk.owner.running = Mock()
        self.assertFalse(self.listener._active_job())
        self.desk.owner.running = ticket
        self.assertTrue(self.listener._active_job())
        for callback, args in self.events:
            callback(*args)
        self.assertIn("작업 종료까지", self.desk.voice.set_text.call_args.args[0])
        self.desk._hidden()
        self.assertIsNone(self.desk.listener)
        self.assertFalse(self.listener._active_job())
        self.assertTrue(self.listener._stop.is_set())

    def test_job_end_prevents_extension_even_before_desk_teardown(self):
        ticket = self.desk.owner.running = Mock()
        self.assertTrue(self.desk.start(ticket, listen=True, listener=self.listener))
        self.assertTrue(self.listener._active_job())
        self.desk.controller.finish()
        self.assertFalse(self.listener._active_job())
        self.desk.close()
        self.assertTrue(self.listener._stop.is_set())
        self.assertIsNone(self.desk.listener)

    def test_no_opt_in_does_not_configure_a_long_lived_session(self):
        ticket = self.desk.owner.running = Mock()
        self.desk.start(ticket)
        self.assertIsNone(self.desk.listener)
        self.new.assert_not_called()

    def test_pending_stop_command_blocks_activation(self):
        self.listener._emit("speech_start")
        self.listener._emit("text", "중지")
        self.assertFalse(self.desk.start(Mock(), listen=True, listener=self.listener))
        self.assertTrue(self.desk.controller.cancelled)
        self.assertIsNone(self.desk.listener)
        self.new.assert_not_called()


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class LiveDeskTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import bridge
        if not bridge.Gtk.init_check()[0]:
            raise SkipTest("No GTK display")
        cls.ui = bridge

    def setUp(self):
        ui = self.ui
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.object(ui.Gtk.Window, "show_all", lambda w: w.get_child().show_all()))
        mocks.enter_context(patch.object(ui.Bridge, "start_shortcut"))
        mocks.enter_context(patch.object(ui, "ROOT")).__truediv__.return_value.is_file.return_value = True
        self.server = mocks.enter_context(patch.object(ui, "Server"))
        self.launch = mocks.enter_context(patch("subprocess.Popen", side_effect=AssertionError("no processes")))
        self.read = mocks.enter_context(patch.object(ui.voice, "Recorder"))
        self.capture = mocks.enter_context(patch.object(ui.Bridge, "stream"))
        self.provider = mocks.enter_context(patch.object(ui, "ask"))
        self.listener = mocks.enter_context(patch("skydive.live_desk.listening.Listener"))
        self.listener.side_effect = lambda cb: Mock(callback=cb)
        self.engine = mocks.enter_context(patch.object(ui, "Engine")).return_value
        self.engine.apps = ["calculator", "browser", "workspace"]
        self.engine.stopped = Event()
        self.release = Event()
        self.engine.perform.side_effect = self.run_job
        self.app = ui.Bridge()
        self.app.set_flags(ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        self.app.activate()
        self.addCleanup(self.shutdown)
        self.desk = self.app.live_desk
        self.assertFalse(self.app.window.get_mapped())
        self.assertFalse(self.desk.active)

    def run_job(self, command, agent, progress):
        self.release.wait(8)
        return dict(ok=True, app="workspace", action="live", planner=command.planner,
                    transport="controls", summary="모의 작업 종료")

    def shutdown(self):
        if self.app.running:
            self.app.stop()
            self.release.set()
            self.wait_for(lambda: self.app.running is None)
        self.app.window.destroy()
        self.app.do_shutdown()
        self.assertFalse(self.app.worker.is_alive())
        for blocked in (self.launch, self.provider, self.capture, self.read):
            blocked.assert_not_called()

    def wait_for(self, predicate):
        context = self.ui.GLib.MainContext.default()
        deadline = monotonic() + 3
        while not predicate():
            if monotonic() >= deadline:
                self.fail("GTK callback did not arrive")
            if not context.iteration(False):
                sleep(.002)

    def flush(self):
        done = Event()
        self.ui.GLib.idle_add(done.set)
        self.wait_for(done.is_set)

    def request(self, listen=False):
        self.app.new_live.clicked()
        dialog = self.app.dialog
        self.assertFalse(dialog.get_mapped())
        self.assertFalse(dialog.handsfree.get_active())
        dialog.goal.set_text("연습 문구 확인")
        dialog.practice.set_active(True)
        dialog.handsfree.set_active(listen)
        dialog.response(self.ui.Gtk.ResponseType.OK)
        ticket = self.app.current
        self.assertEqual(ticket.state, "pending")
        self.assertEqual("마이크 자동 시작" in self.app.audience.get_text(), listen)
        self.assertNotIn("handsfree", ticket.command.wire())
        self.assertIsNone(self.desk.listener)
        return ticket

    def approve(self):
        self.app.apply.clicked()
        self.assertTrue(self.desk.active)
        self.assertTrue(self.desk.panel.get_visible())
        self.assertFalse(self.app.scope.get_visible())
        self.assertIs(self.engine.steering, self.desk.controller)
        self.assertTrue(self.app.entry.get_sensitive())
        self.assertTrue(self.app.prepare.get_sensitive())
        self.assertFalse(self.app.model.get_sensitive())
        return self.desk.controller

    def test_read_mode_disables_writes_and_survives_queue(self):
        self.app.new_live.clicked()
        dlg = self.app.dialog
        dlg.goal.set_text("읽기")
        dlg.sites.set_text("https://example.org/")
        dlg.documents.set_active(True)
        dlg.read_only.set_active(True)
        self.assertFalse(dlg.documents.get_sensitive())
        self.assertFalse(dlg.documents.get_active())
        dlg.response(self.ui.Gtk.ResponseType.OK)
        self.assertTrue(self.app.current.command.read_only)
        self.assertIn("읽기 전용",self.app.current.command.describe())
        self.app.reject.clicked()

    def test_opt_in_is_local_and_bound_to_one_approved_request(self):
        rejected = self.request(listen=True)
        self.app.reject.clicked()
        self.assertEqual(rejected.state, "rejected")
        selected = self.request(listen=True)
        self.listener.assert_not_called()
        self.engine.perform.assert_not_called()
        controller = self.approve()
        self.assertEqual(selected.state, "running")
        self.listener.assert_called_once()
        self.desk.listener.start.assert_called_once()
        self.assertEqual(controller.pending, 1)
        self.assertTrue(self.app.mic.get_style_context().has_class("recording"))

    def test_retarget_restores_goal_without_overwriting_another_draft_or_rearming_voice(self):
        self.engine.perform.side_effect = lambda *a,**kw: dict(ok=False,error="planner_blocked",app="workspace",
                                                               action="live",planner="codex")
        self.app.model.set_active_id("codex")
        self.app.context.set_text("앞선 맥락")
        self.request(listen=True)
        self.app.apply.clicked()
        self.wait_for(lambda:self.app.running is None)
        self.assertTrue(self.app.retry_live.get_visible())
        self.app.entry.set_text("다른 초안")
        self.app.retry_live.clicked()
        d = self.app.dialog
        self.assertEqual(d.goal.committed(),"연습 문구 확인")
        self.assertEqual(d.context,"앞선 맥락")
        self.assertFalse(d.handsfree.get_active())
        self.assertFalse(d.practice.get_active())
        d.sites.set_text("https://example.org/")
        d.response(self.ui.Gtk.ResponseType.OK)
        self.assertEqual(self.app.entry.committed(),"다른 초안")
        self.assertTrue(self.app.current.command.start_on_target)
        self.assertEqual(self.app.current.state,"pending")
        self.app.reject.clicked()

    def test_remote_request_cannot_arm_voice_even_when_a_local_opt_in_is_pending(self):
        local = self.request(listen=True)
        receive = self.server.call_args.args[0]
        command = local.command.wire()
        for message in (dict(op="listen"), dict(op="submit", agent="local", handsfree=True, command=command),
                        dict(op="submit", agent="local", command=dict(command, handsfree=True))):
            with self.assertRaises(ValueError):
                receive(message)
        remote = receive(dict(op="submit", agent="local", command=command))
        self.app.refresh()
        self.app.select.set_active_id(str(remote["request"]["number"]))
        self.assertNotIn("마이크 자동 시작", self.app.audience.get_text())
        self.approve()
        self.assertIsNone(self.desk.listener)
        self.listener.assert_not_called()
        self.assertEqual(local.state, "pending")
        self.assertIn("꺼짐", self.desk.voice.get_text())

    def test_typed_updates_interrupt_a_turn_and_pause_resume_without_a_model_request(self):
        self.request()
        controller = self.approve()
        turn = controller.begin(monotonic() + 1)
        self.app.entry.set_text("ㅎㅏㄴㄱㅡㄹ로 정리")
        self.app.entry.emit("preedit-changed", "ㅈ")
        self.app.prepare.clicked()
        self.assertFalse(controller.messages)
        self.app.entry.emit("preedit-changed", "")
        self.app.entry.emit("activate")
        self.assertTrue(turn.is_set())
        self.assertFalse(controller.commit(turn))
        self.assertEqual(controller.messages, ["한글로 정리"])
        self.assertEqual(self.app.entry.get_text(), "")
        self.desk.hold.clicked()
        self.assertTrue(controller.paused)
        self.desk.hold.clicked()
        self.assertFalse(controller.paused)
        self.app.entry.set_text("제목도 넣어 줘")
        self.app.prepare.clicked()
        updated = controller.begin(monotonic() + 1)
        self.assertEqual(updated.messages, ("한글로 정리", "제목도 넣어 줘"))
        self.assertEqual(controller.received, 0)
        self.assertTrue(controller.commit(updated))
        self.listener.assert_not_called()

    def test_voice_start_silence_text_and_toggle_off_ignore_old_callbacks(self):
        self.request()
        controller = self.approve()
        self.listener.assert_not_called()
        self.app.mic.clicked()
        first = self.desk.listener
        first.callback("ready", "")
        self.flush()
        self.assertEqual(controller.pending, 0)
        self.assertIn("듣는 중", self.desk.voice.get_text())
        turn = controller.begin(monotonic() + 1)
        first.callback("speech_start", "")
        self.assertTrue(turn.is_set())  # No GTK idle needed to interrupt inference.
        self.assertEqual(controller.pending, 1)
        self.flush()
        self.assertIn("보류", self.desk.voice.get_text())
        first.callback("no_speech", "")
        self.assertEqual(controller.pending, 0)
        first.callback("speech_start", "")
        first.callback("text", "첫 번째 요청")
        self.flush()
        self.assertEqual(controller.messages, ["첫 번째 요청"])
        self.assertEqual(controller.received, 1)
        self.assertIn("첫 번째 요청", self.desk.feedback.get_text())
        first.callback("speech_start", "")
        self.app.mic.clicked()
        first.stop.assert_called_once()
        self.assertIsNone(self.desk.listener)
        self.assertEqual(controller.pending, 0)
        self.app.mic.clicked()
        second = self.desk.listener
        self.assertIsNot(first, second)
        second.callback("ready", "")
        first.callback("text", "중지")
        first.callback("closed", "")
        self.flush()
        self.assertIs(self.desk.listener, second)
        self.assertTrue(self.desk.active)
        self.assertFalse(controller.cancelled)
        self.assertEqual(controller.received, 1)

    def test_silent_device_error_and_closed_release_hold_and_keep_typing_available(self):
        self.request(listen=True)
        controller = self.approve()
        listener = self.desk.listener
        listener.callback("ready", "")
        listener.callback("speech_start", "")
        listener.callback("error", "microphone_silent")
        listener.callback("closed", "")
        self.flush()
        self.assertEqual(controller.pending, 0)
        self.assertIn("입력 신호", self.desk.feedback.get_text())
        self.assertTrue(controller.paused)
        self.assertIsNone(self.desk.listener)
        self.assertFalse(self.app.mic.get_style_context().has_class("recording"))
        self.app.entry.set_text("텍스트로 계속")
        self.app.prepare.clicked()
        self.assertEqual(controller.messages, ["텍스트로 계속"])
        self.assertFalse(controller.paused)

    def test_stop_clears_preview_and_discards_late_voice_and_worker_results(self):
        ticket = self.request(listen=True)
        controller = self.approve()
        listener = self.desk.listener
        controller.preview((2, 2, bytes([0, 70, 120]) * 4))
        self.desk.paint()
        self.assertEqual(self.desk.image.get_pixbuf().get_width(), 2)
        listener.callback("ready", "")
        listener.callback("speech_start", "")
        listener.callback("text", "작업 중지")
        self.assertTrue(self.engine.stopped.is_set())
        self.flush()
        self.assertEqual(ticket.state, "cancelled")
        self.assertTrue(controller.closed)
        self.assertIsNone(controller.latest)
        self.assertIsNone(self.desk.image.get_pixbuf())
        self.assertFalse(self.desk.panel.get_visible())
        self.assertIsNone(self.engine.steering)
        self.assertEqual(controller.submit("뒤늦은 지시"), "closed")
        listener.callback("text", "뒤늦은 음성")
        listener.callback("ready", "")
        self.release.set()
        self.wait_for(lambda: self.app.running is None)
        self.assertEqual(ticket.state, "cancelled")
        self.assertFalse(controller.messages)
        self.assertEqual(self.app.headline.get_text(), "중지됨")
        listener.stop.assert_called_once()

    def test_normal_completion_closes_listener_and_does_not_apply_late_text(self):
        ticket = self.request(listen=True)
        controller = self.approve()
        listener = self.desk.listener
        listener.callback("ready", "")
        self.release.set()
        self.wait_for(lambda: self.app.running is None)
        self.assertEqual(ticket.state, "success")
        self.assertTrue(controller.closed)
        self.assertFalse(self.desk.active)
        self.assertIsNone(self.desk.timer)
        self.assertTrue(self.app.scope.get_visible())
        listener.stop.assert_called_once()
        listener.callback("text", "늦은 문장")
        self.flush()
        self.assertFalse(controller.messages)
        self.assertFalse(self.engine.stopped.is_set())
