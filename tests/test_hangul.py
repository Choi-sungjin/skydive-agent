"""Test only in-memory text and isolated, unattached GTK widgets."""
from importlib.util import find_spec
import os
import sys
import unicodedata
from unittest import TestCase, skipUnless

from skydive.hangul import CommittedText, compose


class CompositionTests(TestCase):
    def test_modern_nfd_and_partial_commits(self):
        korean = "".join(map(chr, range(0xAC00, 0xD7A4)))
        self.assertEqual(compose(unicodedata.normalize("NFD", korean)), korean)
        self.assertEqual(compose("한글"), "한글")
        self.assertEqual(compose("ᄒㅏㄴㄱᅳㄹ"), "한글")

    def test_compounds_and_resyllabification(self):
        for raw, expected in [
            ("ㅎㅏㄴㄱㅡㄹ", "한글"), ("ㄱㅗㅏㄴㄱㅖ", "관계"), ("ㄱㅜㅓㄴㄹㅣ", "권리"),
            ("ㅇㅡㅣㅁㅣ", "의미"), ("ㄱㅏㅂㅅㅇㅣ", "값이"), ("ㅇㅣㄹㄱㄷㅏ", "읽다"),
            ("ㄱㅏㄱㅏ", "가가"), ("ㄷㅏㄹㄱㅏ", "달가"), ("ㅇㅓㅄㅇㅓ", "없어"),
            ("ㄲㅗㅊ", "꽃"), ("ㅇㅣㅆㄷㅏ", "있다"), ("ㅂㅗㅏㅣ", "봬"),
            ("ㅎㅏㅋㅋ", "하ㅋㅋ"), ("ㄱㅗㅁㅏㅇㅝㅎㅎ", "고마워ㅎㅎ"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(compose(raw), expected)
                state, visible = CommittedText(), ""
                for part in raw:
                    end = len(visible) + 1
                    visible, cursor, anchor = state.edit(visible + part, end, end)
                    self.assertEqual((cursor, anchor), (len(visible), len(visible)))
                self.assertEqual(visible, expected)

    def test_no_compatibility_normalization_of_non_hangul_or_urls(self):
        keep = "예시ㅋㅋ ㅎㅎ ㅜㅜ ㅎ ㅏ ㄴ 123 + 45 e\u0301 ① Ａ example https://example.com/ㅎㅏㄴ"
        self.assertEqual(compose(keep), keep)
        self.assertEqual(compose("URL https://example.com/abc ㅎㅏㄴㄱㅡㄹ"), "URL https://example.com/abc 한글")

    def test_edited_suffix_and_selection_direction(self):
        state = CommittedText()
        self.assertEqual(state.edit("aㅎㅏz", 3, 3), ("a하z", 2, 2))
        self.assertEqual(state.edit("a하ㄴz", 3, 3), ("a한z", 2, 2))
        self.assertEqual(state.edit("aㅎㅏㄴㄱㅡㄹz", 1, 7), ("a한글z", 1, 3))
        self.assertEqual(state.edit("abc", 2, 2), ("abc", 2, 2))


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class KoreanEntryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive.bridge import GLib, Gtk, HangulEntry
        if not Gtk.init_check()[0]:
            from unittest import SkipTest
            raise SkipTest("GTK display unavailable")
        cls.Gtk, cls.GLib, cls.Entry = Gtk, GLib, HangulEntry

    def entry(self):
        widget = self.Entry()
        self.addCleanup(widget.destroy)
        return widget

    def drain(self):
        context = self.GLib.MainContext.default()
        for _ in range(50):
            if not context.pending():
                break
            context.iteration(False)

    def test_quartz_registry_loaded_for_framework_python(self):
        if sys.platform != "darwin" or "GTK_IM_MODULE" in os.environ or "GTK_IM_MODULE_FILE" in os.environ:
            self.skipTest("Default macOS input method required")
        ctx = self.Gtk.IMMulticontext()
        ctx.get_preedit_string()
        self.assertEqual(ctx.get_context_id(), "quartz")

    def test_incremental_commits_keep_cursor_inside_sentence(self):
        entry = self.entry()
        entry.set_text("ABC  123")
        entry.set_position(4)
        for ch in "ㅎㅏㄴㄱㅡㄹ":
            entry.set_position(entry.insert_text(ch, entry.get_position()))
            self.drain()
        self.assertEqual(entry.get_text(), "ABC 한글 123")
        self.assertEqual(entry.get_position(), 6)
        self.assertFalse(entry.get_selection_bounds())

    def test_preedit_is_never_rewritten_or_partially_submitted(self):
        entry = self.entry()
        entry.set_text("ㅎㅏㄴㄱㅡㄹ")
        entry.emit("preedit-changed", "ㅈ")
        self.drain()
        self.assertEqual(entry.get_text(), "ㅎㅏㄴㄱㅡㄹ")
        self.assertEqual(entry.committed(), "")
        entry.emit("preedit-changed", "")
        self.assertEqual(entry.committed(), "한글")

    def test_paste_preserves_backward_selection_and_speech(self):
        entry = self.entry()
        entry.set_text("xㅎㅏㄴㄱㅡㄹy")
        entry.select_region(7, 1)
        self.drain()
        self.assertEqual((entry.get_position(), entry.props.selection_bound), (1, 3))
        entry.set_text(unicodedata.normalize("NFD", "계산기 열기"))
        entry.set_position(-1)
        self.assertEqual(entry.committed(), "계산기 열기")
        self.assertEqual(entry.get_position(), len("계산기 열기"))
