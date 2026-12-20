"""Prompt, voice and text movement tests on isolated GTK widgets."""
from importlib.util import find_spec
from contextlib import ExitStack
from time import monotonic, sleep
from unittest import TestCase, skipUnless, SkipTest
from unittest.mock import patch


@skipUnless(find_spec("gi"), "Install PyGObject for the desktop tests")
class FrontTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import bridge
        if not bridge.Gtk.init_check()[0]:
            raise SkipTest("no graphical desktop")
        cls.ui = bridge

    def setUp(self):
        ui = self.ui
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("Engine", "Server", "Bridge.start_shortcut"):
            stack.enter_context(patch("skydive.bridge."+name))
        stack.enter_context(patch.object(ui.Gtk.Window, "show_all", lambda w:w.get_child().show_all()))
        stack.enter_context(patch.object(ui.Gtk.Window, "present"))
        self.status = stack.enter_context(patch("skydive.voice.status", return_value={"ok": True, "fallback": True, "speaker": True}))
        self.record = stack.enter_context(patch("skydive.voice.Recorder"))
        self.speak = stack.enter_context(patch("skydive.voice.Speaker"))
        self.ask = stack.enter_context(patch("skydive.bridge.ask",return_value="응답 문장"))
        self.app = ui.Bridge(audio=self.status.return_value)
        self.app.engine.apps=["browser","workspace"]
        self.app.set_flags(ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register())
        self.app.activate()
        self.addCleanup(self.end)

    def end(self):
        self.app.do_shutdown()
        self.app.window.destroy()

    def until(self, test):
        ctx = self.ui.GLib.MainContext.default()
        end = monotonic() + 3
        while not test():
            if monotonic() >= end:
                self.fail("GTK callback timeout")
            if not ctx.iteration(False):
                sleep(.001)

    def test_independent_shortcuts_and_strict_local_reopen(self):
        app = self.app
        app.hotkeys = "default"  # Independent of the owner’s saved preference.
        proc = app.shortcut = object()
        try:
            app.entry.set_text("명령 초안")
            with patch.object(app, "present_prompt", return_value=False) as summon:
                app.shortcut_event(proc,"unavailable")
                app.shortcut_event(proc,"summon_ready")
                bar = app.window.get_titlebar()
                self.assertIn("Space",bar.get_subtitle())
                self.assertNotIn("F12",bar.get_subtitle())
                app.shortcut_event(object(),"summon")
                with self.assertRaises(ValueError):
                    app.receive({"op":"show","text":"새 내용"})
                summon.assert_not_called()
                app.shortcut_event(proc,"summon")
                self.assertEqual(summon.call_count,1)
                app.shortcut_event(proc,"ready")
                self.assertIn("F12",bar.get_subtitle())
                self.assertEqual(app.receive({"op":"show"}), {"ok":True})
                self.until(lambda: summon.call_count == 2)
                app.shortcut_event(proc,"disconnected")
                self.assertNotIn("Space",bar.get_subtitle())
                self.assertEqual(app.entry.committed(),"명령 초안")
                self.assertFalse(app.inbox.pending())
        finally:
            app.shortcut = None

    def test_multiline_context_stays_separate_in_all_modes(self):
        a = self.app
        a.model.set_active_id("codex")
        a.entry.set_text("한글로\n작성해 줘")
        a.context.set_text("읽는 사람\n개발자")
        for trigger in (a.new_live,a.new_mission):
            trigger.clicked()
            self.assertEqual(a.dialog.planner.get_active_id(), "codex")
            self.assertEqual(a.dialog.goal.get_text(), "한글로\n작성해 줘")
            if trigger is a.new_live:
                a.dialog.sites.set_text("https://example.org/")
            self.assertEqual(a.dialog.proposal().context, "읽는 사람\n개발자")
            a.dialog.response(self.ui.Gtk.ResponseType.CANCEL)
        self.ask.assert_not_called()
        a.prepare.clicked()
        self.until(lambda: not a.preparing)
        self.ask.assert_called_once_with("codex","한글로\n작성해 줘","읽는 사람\n개발자")
        a.to_context.clicked()
        self.assertEqual(a.context.get_text(),"읽는 사람\n개발자\n응답 문장")

    def test_explicit_voice_replaces_only_selected_text_and_never_submits(self):
        a = self.app
        a.entry.set_text("메모를 작성해")
        a.context.set_text("초안: 교체 끝")
        a.context.select_region(4,6)
        a.focus_editor(a.context)
        self.record.return_value.listen.return_value="ㅎㅏㄴㄱㅡㄹ"
        a.listen()
        self.until(lambda: not a.preparing)
        self.assertEqual(a.entry.get_text(),"메모를 작성해")
        self.assertEqual(a.context.get_text(),"초안: 한글 끝")
        self.assertFalse(a.inbox.pending())
        self.ask.assert_not_called()
        self.speak.assert_not_called()

    def test_reorder_compact_refresh_keeps_draft_and_caret(self):
        a=self.app
        a.entry.set_text("첫 줄\n둘째 줄")
        a.entry.set_position(5)
        a.up.clicked()
        self.assertEqual(a.entry.get_text(),"둘째 줄\n첫 줄")
        a.context.set_text("남길 정보")
        cursor = a.entry.get_position()
        a.compact_button.clicked()
        self.assertTrue(a.compact)
        self.assertFalse(a.details.get_visible())
        a.refresh_button.clicked()
        self.until(lambda:a.refresh_button.get_sensitive())
        self.assertEqual((a.entry.get_text(), a.context.get_text()), ("둘째 줄\n첫 줄", "남길 정보"))
        self.assertEqual(a.entry.get_position(), cursor)
        a.swap.clicked()
        self.assertEqual(a.context.get_text(),"둘째 줄\n첫 줄")
        self.ask.assert_not_called()

    def test_floating_text_follows_the_source_and_readback_is_opt_in(self):
        a = self.app
        a.prepared("codex",a.gate.snapshot(),"답변입니다",None)
        self.speak.assert_not_called()
        a.float_button.clicked()
        self.assertEqual(a.floating.text.get_buffer(),a.output)
        a.floating.source.set_active_id("context")
        a.context.set_text("실시간 수정")
        self.assertEqual(a.floating.text.get_buffer(),a.context.get_buffer())
        a.read_button.clicked()
        self.until(lambda:a.readback is None)
        self.speak.return_value.speak.assert_called_once_with("답변입니다")
