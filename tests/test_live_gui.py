"""Exercise real GTK widgets and tickets without mapping a window or using real input."""
from contextlib import ExitStack
from importlib.util import find_spec
from threading import Event
from time import monotonic, sleep
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import patch


def _show_contents_only(window):
    # Expose children for visibility assertions without showing a desktop window.
    window.get_child().show_all()


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class LiveGuiTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import bridge
        if not bridge.Gtk.init_check()[0]:
            raise SkipTest("GTK display unavailable")
        cls.ui = bridge

    def setUp(self):
        ui = self.ui
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        mocks.enter_context(patch.object(ui.Gtk.Window, "show_all", _show_contents_only))
        mocks.enter_context(patch.object(ui.Bridge, "start_shortcut"))
        self.server = mocks.enter_context(patch.object(ui, "Server"))
        self.engine = mocks.enter_context(patch.object(ui, "Engine")).return_value
        self.engine.apps = ["browser", "workspace", "calculator"]
        self.engine.stopped = Event()
        self.windows = mocks.enter_context(patch("skydive.live_scope.local_windows", return_value=[
            dict(pid=200 + i, window=300 + i, name=f"Fixture {i}", bundle=f"org.example.app{i}")
            for i in range(7)
        ]))
        self.capture = mocks.enter_context(patch.object(ui.Bridge, "stream"))
        self.provider = mocks.enter_context(patch.object(ui, "ask"))
        self.process = mocks.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")))
        self.app = ui.Bridge()
        self.app.set_flags(ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        self.app.activate()
        self.addCleanup(self.shutdown)
        self.assertFalse(self.app.window.get_mapped())
        self.assertTrue(self.app.new_live.get_sensitive())
        self.assertTrue(self.app.new_mission.get_sensitive())

    def shutdown(self):
        self.app.window.destroy()
        self.app.do_shutdown()
        self.assertFalse(self.app.worker.is_alive())
        self.capture.assert_not_called()
        self.provider.assert_not_called()
        self.process.assert_not_called()

    def wait_for(self, condition):
        context = self.ui.GLib.MainContext.default()
        deadline = monotonic() + 3
        while not condition():
            if monotonic() > deadline:
                self.fail("GTK callback did not arrive")
            if not context.iteration(False):
                sleep(.002)

    def type_text(self, entry, raw):
        # Mimic an IME committing a character at a time across queue refreshes.
        entry.set_position(-1)
        for ch in raw:
            entry.set_position(entry.insert_text(ch, entry.get_position()))
            self.app.refresh()
            self.wait_for(lambda: entry._idle is None)
        self.assertEqual(entry.get_position(), len(entry.get_text()))
        self.assertFalse(entry.get_selection_bounds())

    def dialog(self, button):
        button.clicked()
        dialog = self.app.dialog
        self.assertFalse(dialog.get_mapped())
        return dialog

    def assert_video_consent(self, profile):
        ui = self.app
        self.assertTrue(ui.audience.get_visible())
        self.assertTrue(ui.audience.get_style_context().has_class("disclosure"))
        self.assertIn("MP4", ui.audience.get_text())
        self.assertIn(self.ui.AGENTS[profile], ui.audience.get_text())
        self.assertIn("영상 전송", ui.apply.get_label())
        self.assertTrue(ui.apply.get_sensitive())
        self.assertEqual(ui.current.state, "pending")
        self.assertIsNone(ui.running)
        self.engine.perform.assert_not_called()

    def test_incremental_korean_in_main_prompt_live_goal_and_cancel(self):
        app = self.app
        self.type_text(app.entry, "ABC 한ㄱㅡㄹ ㄱㅏㅂㅅㅇㅣ 42")
        self.assertEqual(app.entry.get_text(), "ABC 한글 값이 42")
        app.entry.emit("preedit-changed", "ㄷ")
        app.refresh()
        app.entry.emit("activate")
        self.assertFalse(app.preparing)
        app.entry.emit("preedit-changed", "")
        dialog = self.dialog(app.new_live)
        self.assertEqual(dialog.goal.get_text(), "ABC 한글 값이 42")
        self.type_text(dialog.goal, " ㄷㅏㄹㄱ ㄱㅗㅏㄴㄹㅣㅋㅋ")
        self.assertEqual(dialog.goal.get_text(), "ABC 한글 값이 42 닭 관리ㅋㅋ")
        dialog.response(self.ui.Gtk.ResponseType.CANCEL)
        self.assertIsNone(app.dialog)
        self.assertFalse(app.inbox.pending())
        self.assertEqual(app.entry.get_text(), "ABC 한글 값이 42")
        self.windows.assert_not_called()
        self.engine.perform.assert_not_called()

    def test_explicit_local_picker_and_mp4_scope_before_rejection(self):
        app = self.app
        d = self.dialog(app.new_live)
        self.assertTrue(d.planner.set_active_id("gemini-helium-xhigh-2"))
        self.assertIn("MP4", d.notice.get_text())
        self.assertTrue(d.browser.get_active())
        self.assertFalse(d.documents.get_active())
        self.windows.assert_not_called()
        d.load_windows.clicked()
        self.wait_for(lambda: len(d.window_checks) == 7)
        self.assertFalse(any(box.get_active() for box, _ in d.window_checks))
        for box, _ in d.window_checks[:6]:
            box.set_active(True)
        self.assertFalse(d.window_checks[6][0].get_sensitive())
        for box, _ in d.window_checks[1:6]:
            box.set_active(False)
        self.assertTrue(d.window_checks[6][0].get_sensitive())
        self.type_text(d.goal, "ㅎㅏㄴㄱㅡㄹ ㅇㅣㄹㄱㄱㅣ")
        d.documents.set_active(True)
        d.limit.set_value(23)
        d.sites.set_text("http://localhost")
        d.response(self.ui.Gtk.ResponseType.OK)
        self.assertIs(app.dialog, d)
        self.assertFalse(app.inbox.pending())
        d.sites.set_text("https://example.com, https://www.python.org")
        d.response(self.ui.Gtk.ResponseType.OK)
        self.assertIsNone(app.dialog)
        ticket = app.current
        cmd = ticket.command
        self.assertEqual((cmd.action, cmd.goal, cmd.limit), ("live", "한글 읽기", 23))
        self.assertEqual([w.window for w in cmd.windows], [300])
        self.assertTrue(cmd.documents)
        preview = app.preview.get_text(app.preview.get_start_iter(), app.preview.get_end_iter(), True)
        self.assertIn("Fixture 0", preview)
        self.assertNotIn("Fixture 1", preview)
        self.assertTrue(all(site in preview for site in cmd.sites))
        # The IPC listener cannot reproduce the UI-only grant, even with its IDs.
        receive = self.server.call_args.args[0]
        self.assertEqual(receive(dict(op="submit", agent="external", command=cmd.wire()))["error"],
                         "local_window_picker_required")
        self.assert_video_consent("gemini-helium-xhigh-2")
        app.reject.clicked()
        self.assertEqual(ticket.state, "rejected")
        self.assertFalse(app.apply.get_sensitive())
        self.engine.perform.assert_not_called()

    def test_document_goal_and_required_words_follow_model_and_composition(self):
        app = self.app
        app.prepared("mic", app.gate.snapshot(), "한글", None)
        self.assertEqual(app.entry.get_text(), "한글")
        d = self.dialog(app.new_mission)
        self.type_text(d.goal, " ㄱㅏㅂㅅ ㅇㅣㄹㄱㄱㅣ")
        self.type_text(d.required, "ㄷㅏㄹㄱ, ㄱㅗㅏㄴㄱㅖ, ABC 42")
        for profile in ("gemini-helium-xhigh-2", "ollama-vl", "muse-glimmer-1.5", "gemini-helium-xhigh"):
            self.assertTrue(d.planner.set_active_id(profile))
            self.assertEqual("MP4" in d.notice.get_text(), profile.startswith("gemini-"))
        d.response(self.ui.Gtk.ResponseType.OK)
        self.assertEqual(app.current.command.goal, "한글 값 읽기")
        self.assertEqual(app.current.command.required, ("닭", "관계", "ABC 42"))
        self.assert_video_consent("gemini-helium-xhigh")
        app.reject.clicked()
        self.engine.perform.assert_not_called()

    def test_approval_progress_and_stop_ignore_late_completion(self):
        def fake_run(command, agent, progress):
            progress(dict(step=2, limit=18, planner=command.planner, app="browser",
                          phase="watching", clips=2, frames=24))
            self.engine.stopped.wait(3)
            return dict(ok=True, app="workspace", action="live", summary="late result")

        self.engine.perform.side_effect = fake_run
        app = self.app
        d = self.dialog(app.new_live)
        d.goal.set_text("연습 창 확인")
        d.practice.set_active(True)
        d.response(self.ui.Gtk.ResponseType.OK)
        self.assert_video_consent("gemini-helium-xhigh")
        ticket = app.current
        app.video_stop = Event()
        watching = app.video_stop
        app.apply.clicked()
        self.wait_for(lambda: app.meter.get_fraction() > 0)
        self.engine.perform.assert_called_once()
        self.assertTrue(watching.is_set())
        self.assertFalse(app.watch.get_sensitive())
        self.assertEqual(ticket.progress["clips"], 2)
        self.assertEqual(ticket.state, "running")
        app.activate_action("halt", None)
        self.wait_for(lambda: app.running is None)
        self.assertTrue(self.engine.stopped.is_set())
        self.assertEqual(ticket.state, "cancelled")
        self.assertFalse(app.meter.get_visible())
        self.assertFalse(app.apply.get_sensitive())
        output = app.output.get_text(app.output.get_start_iter(), app.output.get_end_iter(), True)
        self.assertNotIn("late result", output)
