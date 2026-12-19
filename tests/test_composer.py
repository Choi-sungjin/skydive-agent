"""Local editor tests. GTK widgets are never mapped and events are synthetic."""
from importlib.util import find_spec
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import Mock, patch


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class ComposerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import composer
        if not composer.Gtk.init_check()[0]:
            raise SkipTest("GTK display unavailable")
        cls.ui = composer

    def editor(self, text="", **kwargs):
        view = self.ui.Composer(text=text, **kwargs)
        self.addCleanup(view.destroy)
        self.assertIsInstance(view, self.ui.Gtk.TextView)
        self.assertFalse(view.get_mapped())
        return view

    def key(self, view, key, modifiers=0, consumed=False):
        gdk = self.ui.Gdk
        event = gdk.Event.new(gdk.EventType.KEY_PRESS)
        event.keyval = key
        event.state = modifiers
        with patch.object(view, "im_context_filter_keypress", return_value=consumed):
            self.assertTrue(view.emit("key-press-event", event))

    def test_live_compounds_and_nfd_while_editing_a_middle_line(self):
        view = self.editor("시작\n\n끝")
        view.set_position(3)
        context = self.ui.GLib.MainContext.default()
        for char in "한ㄱㅡㄹ ㄱㅏㅂㅅ ㄱㅗㅏㄴㄹㅣ ABC 42":
            view.set_position(view.insert_text(char, view.get_position()))
            for _ in range(50):
                if view._idle is None:
                    break
                context.iteration(False)
            self.assertIsNone(view._idle)
        self.assertEqual(view.get_text(), "시작\n한글 값 관리 ABC 42\n끝")
        self.assertEqual(view.get_position(), len("시작\n한글 값 관리 ABC 42"))
        self.assertEqual(view.get_selection_bounds(), ())

    def test_enter_requires_committed_content_shift_enter_replaces_selection(self):
        view = self.editor(placeholder_text="목표 입력")
        gdk = self.ui.Gdk
        replies = []
        view.connect("activate", lambda widget: replies.append(widget.committed()))
        self.assertEqual(view.get_placeholder_text(), "목표 입력")
        self.key(view, gdk.KEY_Return)
        view.set_text("문장")
        self.key(view, gdk.KEY_Return, consumed=True)
        view.emit("preedit-changed", "중")
        self.key(view, gdk.KEY_Return)
        view.emit("activate")
        self.assertFalse(view.insert_voice("추가"))
        self.assertFalse(view.move_lines(-1))
        self.assertEqual(view.committed(), "")
        self.assertEqual(replies, [])
        view.emit("preedit-changed", "")
        self.key(view, gdk.KEY_KP_Enter)
        self.assertEqual(replies, ["문장"])
        view.set_text("앞 가운데 뒤")
        view.select_region(1, 6)
        self.key(view, gdk.KEY_Return, gdk.ModifierType.SHIFT_MASK)
        self.assertEqual(view.committed(), "앞\n뒤")
        self.assertEqual(view.get_position(), 2)
        self.assertEqual(replies, ["문장"])
        self.key(view, gdk.KEY_Return)
        self.assertEqual(replies[-1], "앞\n뒤")

    def test_native_buffer_limits_and_context_independence(self):
        prompt = self.editor()
        context = self.editor(max_length=2000)
        self.assertEqual(prompt.get_max_length(), 1000)
        for view in (prompt, context):
            limit = view.get_max_length()
            view.set_text("가" * (limit - 3) + "끝")
            view.set_position(limit-3)
            view.get_buffer().insert_at_cursor("A한글")
            self.assertEqual(view.committed(), "가" * (limit-3) + "A한끝")
            view.get_buffer().insert_at_cursor("x")
            self.assertEqual(len(view.get_text()), limit)
        prompt.set_text("")
        self.assertEqual(len(context.get_text()), 2000)

    def test_voice_is_atomic_and_keeps_surrounding_text(self):
        view = self.editor("앞 기존 뒤", max_length=10)
        view.select_region(4, 2)
        self.assertTrue(view.insert_voice("ㅎㅏㄴㄱㅡㄹ"))
        self.assertEqual(view.committed(), "앞 한글 뒤")
        self.assertEqual(view.get_position(), 4)
        self.assertTrue(view.insert_voice("\r\n음성"))
        self.assertEqual(view.committed(), "앞 한글\n음성 뒤")
        view.select_region(4, 2)
        for invalid in ("", "   ", "잘못\x00", "넘치는 긴 입력"):
            self.assertFalse(view.insert_voice(invalid))
            self.assertEqual(view.committed(), "앞 한글\n음성 뒤")
            self.assertEqual(view.get_selection_bounds(), (2, 4))
        view.set_editable(False)
        self.assertFalse(view.insert_voice("대체"))

    def test_alt_arrow_moves_current_line_and_preserves_caret(self):
        view = self.editor("first\n값이\nlast")
        view.set_position(7)
        gdk = self.ui.Gdk
        self.key(view, gdk.KEY_Up, gdk.ModifierType.MOD1_MASK)
        self.assertEqual(view.committed(), "값이\nfirst\nlast")
        self.assertEqual(view.get_position(), 1)
        self.assertFalse(view.move_lines(-1))
        self.key(view, gdk.KEY_Down, gdk.ModifierType.MOD1_MASK)
        self.assertEqual(view.get_position(), 7)
        self.assertEqual(view.committed(), "first\n값이\nlast")
        self.assertTrue(view.move_lines(1))
        self.assertFalse(view.move_lines(1))
        self.assertEqual(view.get_position(), len("first\nlast\n값"))

    def test_move_selected_lines_with_backward_selection_and_blank_lines(self):
        view = self.editor("첫줄\nA\nB\n\n끝")
        view.select_region(7, 3)
        self.assertTrue(view.move_lines(-1))
        self.assertEqual(view.committed(), "A\nB\n첫줄\n\n끝")
        self.assertEqual(view.get_position(), 0)
        self.assertEqual(view.get_selection_bounds(), (0, 4))
        self.assertTrue(view.move_lines(1))
        self.assertEqual(view.get_selection_bounds(), (3, 7))
        self.assertEqual(view.committed(), "첫줄\nA\nB\n\n끝")

    def test_same_buffer_native_drag_moves_even_at_limit(self):
        view = self.editor("간다 123", max_length=6)
        view.select_region(3, 6)
        self.assertFalse(view.move_selection(5))
        self.assertTrue(view.move_selection(0))
        self.assertEqual(view.get_text(), "123간다 ")
        self.assertEqual(view.get_selection_bounds(), (0, 3))
        context = Mock()
        context.get_selected_action.return_value = self.ui.Gdk.DragAction.MOVE
        drop_position = view.get_buffer().get_end_iter()
        with patch.object(self.ui.Gtk, "drag_get_source_widget", return_value=view), \
                patch.object(self.ui.Gtk, "drag_finish") as finish, \
                patch.object(view, "window_to_buffer_coords", return_value=(20, 5)), \
                patch.object(view, "get_iter_at_position", return_value=(True, drop_position, 0)):
            self.assertTrue(view.do_drag_drop(context, 20, 5, 101))
            finish.assert_called_once_with(context, True, False, 101)
        self.assertEqual(view.committed(), "간다 123")
        self.assertEqual(view.get_selection_bounds(), (3, 6))
