"""Transport choices and approval disclosures with GTK children but no displayed windows."""
from contextlib import ExitStack
from importlib.util import find_spec
from threading import Event
from time import monotonic, sleep
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import patch


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class FrameGuiTests(TestCase):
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
        mocks.enter_context(patch.object(ui.Gtk.Window, "show_all", lambda w: w.get_child().show_all()))
        mocks.enter_context(patch.object(ui.Bridge, "start_shortcut"))
        mocks.enter_context(patch.object(ui, "Server"))
        self.provider = mocks.enter_context(patch.object(ui, "ask"))
        self.capture = mocks.enter_context(patch.object(ui.Bridge, "stream"))
        self.launch = mocks.enter_context(patch("subprocess.Popen", side_effect=AssertionError("no processes")))
        self.engine = mocks.enter_context(patch.object(ui, "Engine")).return_value
        self.engine.apps = ["calculator", "browser", "workspace"]
        self.engine.stopped = Event()
        self.app = ui.Bridge()
        self.app.set_flags(ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        self.app.activate()
        self.addCleanup(self.shutdown)
        self.assertFalse(self.app.window.get_mapped())

    def shutdown(self):
        self.app.window.destroy()
        self.app.do_shutdown()
        self.assertFalse(self.app.worker.is_alive())
        self.provider.assert_not_called()
        self.capture.assert_not_called()
        self.launch.assert_not_called()

    def wait_for(self, condition):
        context = self.ui.GLib.MainContext.default()
        deadline = monotonic() + 5
        while not condition():
            if monotonic() > deadline:
                self.fail("GTK callback timed out")
            if not context.iteration(False):
                sleep(.002)

    def dialog(self, button, planner):
        self.assertTrue(self.app.model.set_active_id(planner))
        self.app.entry.set_text("합성 화면 테스트")
        button.clicked()
        d = self.app.dialog
        if button is self.app.new_live:
            d.sites.set_text("https://example.org/")
        self.assertFalse(d.get_mapped())
        self.assertEqual(d.planner.get_active_id(), planner)
        self.assertTrue(d.frames.get_visible())
        self.assertEqual(d.frames.get_label(), "영상 프레임 직접 전달")
        return d

    def test_both_dialogs_default_by_profile_and_reset_on_planner_change(self):
        for button in (self.app.new_mission, self.app.new_live):
            d = self.dialog(button, "claude-team")
            self.assertTrue(d.frames.get_active())
            for planner in self.ui.frame_media.PROFILES:
                with self.subTest(dialog=d.get_title(), planner=planner):
                    self.assertTrue(d.planner.set_active_id(planner))
                    self.assertTrue(d.frames.get_active())
                    self.assertIn(self.ui.frame_media.notice(planner), d.notice.get_text())
                    self.assertTrue(d.proposal().wire()["frames"])
                    self.assertEqual(d.frames.get_sensitive(), planner not in self.ui.frame_media.LOCALS)
                    d.frames.set_active(False)
                    self.assertEqual(d.proposal().frames, planner in self.ui.frame_media.LOCALS)
            self.assertFalse(d.planner.set_active_id("ollama"))
            for planner in self.ui.VIDEO_PROFILES:
                self.assertTrue(d.planner.set_active_id(planner))
                self.assertFalse(d.frames.get_sensitive())
                self.assertFalse(d.frames.get_active())
                self.assertFalse(d.proposal().frames)
                self.assertIn("MP4", d.notice.get_text())
            d.response(self.ui.Gtk.ResponseType.CANCEL)
        self.assertFalse(self.app.inbox.pending())
        self.engine.perform.assert_not_called()

    def test_scope_and_pinned_consent_match_real_transfer(self):
        app = self.app
        for button in (app.new_live, app.new_mission):
            for planner in ("codex", "claude-personal", "grok", "ollama-vl", "muse-glimmer-1.5"):
                with self.subTest(planner=planner):
                    d = self.dialog(button, planner)
                    d.response(self.ui.Gtk.ResponseType.OK)
                    cmd = app.current.command
                    self.assertTrue(cmd.frames)
                    self.assertEqual(cmd.planner, planner)
                    notice = self.ui.frame_media.notice(planner)
                    self.assertIn(notice, app.audience.get_text())
                    self.assertIn(notice, cmd.describe())
                    self.assertTrue(app.audience.get_style_context().has_class("disclosure"))
                    self.assertIn("프레임 전달", app.apply.get_label())
                    self.assertNotIn("MP4", app.audience.get_text())
                    app.reject.clicked()
        self.engine.perform.assert_not_called()

    def test_opt_out_and_external_controls_request_cannot_be_upgraded(self):
        app = self.app
        for button, mode in ((app.new_live, "버튼·입력란 정보"), (app.new_mission, "기기 내 영상 분석")):
            d = self.dialog(button, "codex")
            d.frames.set_active(False)
            self.assertIn(mode, d.mode.get_text())
            d.response(self.ui.Gtk.ResponseType.OK)
            self.assertFalse(app.current.command.frames)
            self.assertIn(mode, app.audience.get_text())
            self.assertEqual(app.apply.get_label(), "범위 승인하고 실행")
            app.reject.clicked()
        reply = app.inbox.receive(dict(op="submit", agent="observer", command=dict(
            app="workspace", action="live", goal="앱 확인", planner="claude-team")))
        self.assertTrue(reply["ok"])
        app.refresh()
        self.assertFalse(app.current.command.frames)
        self.assertIn("버튼·입력란 정보", app.audience.get_text())
        app.reject.clicked()
        self.engine.perform.assert_not_called()

    def test_progress_and_summary_show_confirmed_driver_model_and_format(self):
        app = self.app
        finish = Event()
        self.addCleanup(finish.set)
        model = "claude-sonnet-5-5"
        transport = self.ui.frame_media.TRANSPORT

        def fake(command, agent, progress):
            progress(dict(planner=command.planner, model=model, transport=transport,
                          phase="watching", app="browser", step=2, clips=1, frames=6))
            finish.wait(5)
            return dict(ok=True, app="workspace", action="live", planner=command.planner,
                        model=model, transport=transport, video_clips=1, steps=[])

        self.engine.perform.side_effect = fake
        d = self.dialog(app.new_live, "claude-team")
        d.response(self.ui.Gtk.ResponseType.OK)
        self.engine.perform.assert_not_called()
        app.apply.clicked()
        self.wait_for(lambda: app.meter.get_fraction() > 0)
        self.assertIn(self.ui.AGENTS["claude-team"], app.feedback.get_text())
        self.assertIn(model, app.privacy.get_text())
        self.assertIn("영상 프레임", app.video_label.get_text())
        self.assertNotIn("MP4", app.video_label.get_text())
        finish.set()
        self.wait_for(lambda: app.running is None)
        text = app.output.get_text(*app.output.get_bounds(), True)
        for value in (model, self.ui.AGENTS["claude-team"], "영상 프레임"):
            self.assertIn(value, text)
        self.engine.perform.assert_called_once()

    def test_distinct_labels_and_no_guessing_missing_model(self):
        for transport, label in (("video/mp4", "MP4"), ("ordered-rgb", "영상 프레임"),
                                 ("controls", "버튼·입력란 정보"), ("local_analysis", "기기 내 영상 분석")):
            text = self.ui.summary(dict(ok=True, app="workspace", action="mission", planner="codex",
                                        model="codex", transport=transport))
            self.assertIn(label, text)
            self.assertIn("모델 ID 미제공", text)
