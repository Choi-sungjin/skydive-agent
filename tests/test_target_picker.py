"""Offline live target selection. Never map the dialog, inspect real windows or open apps."""
from contextlib import ExitStack
from importlib.util import find_spec
from time import monotonic, sleep
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import patch


@skipUnless(find_spec("gi"), "GTK is optional for CLI tests")
class TargetPickerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import bridge
        if not bridge.Gtk.init_check()[0]:
            raise SkipTest("GTK display unavailable")
        cls.ui = bridge

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.listing = stack.enter_context(patch("skydive.live_scope.local_windows"))
        self.focus = stack.enter_context(patch("skydive.live_scope.native_action"))
        self.forbidden = [stack.enter_context(patch(target, side_effect=AssertionError(target)))
                          for target in ("subprocess.Popen", "socket.getaddrinfo", "socket.socket.connect")]
        self.parent = self.ui.Gtk.Window()
        self.addCleanup(self.parent.destroy)
        self.items = [dict(pid=100 + i, window=200 + i, name=name, bundle=f"org.test.app{i}")
                      for i, name in enumerate(["Notes", "Google Chrome", "Calculator"])]

    def tearDown(self):
        for blocked in self.forbidden:
            blocked.assert_not_called()

    def dialog(self, goal="작업 확인"):
        d = self.ui.LiveDialog(self.parent, "codex", goal)
        self.addCleanup(d.destroy)
        self.assertFalse(d.get_mapped())
        self.listing.assert_not_called()
        return d

    def wait_for_picker(self, d):
        context = self.ui.GLib.MainContext.default()
        deadline = monotonic() + 3
        while not d.load_windows.get_sensitive():
            self.assertLess(monotonic(), deadline)
            if not context.iteration(False):
                sleep(.002)

    def test_empty_scope_is_blocked_and_practice_is_explicit(self):
        d = self.dialog()
        ok = d.get_widget_for_response(self.ui.Gtk.ResponseType.OK)
        self.assertFalse(d.practice.get_active())
        self.assertFalse(ok.get_sensitive())
        self.assertIn("선택", d.target_hint.get_text())
        with self.assertRaisesRegex(ValueError, "^live_target_required$"):
            d.proposal()
        d.practice.set_active(True)
        self.assertTrue(ok.get_sensitive())
        self.assertTrue(d.proposal().browser)
        self.assertFalse(d.proposal().start_on_target)
        d.sites.set_text("https://example.com")
        self.assertFalse(d.practice.get_sensitive())
        self.assertFalse(d.practice.get_active())
        self.assertTrue(d.proposal().start_on_target)
        d.browser.set_active(False)
        self.assertFalse(ok.get_sensitive())
        self.assertFalse(d.practice.get_sensitive())
        d.documents.set_active(True)
        self.assertTrue(ok.get_sensitive())
        self.assertFalse(d.proposal().browser)
        self.assertFalse(d.proposal().start_on_target)
        self.assertFalse(d.proposal().sites)
        d.read_only.set_active(True)
        self.assertFalse(ok.get_sensitive())

    def test_only_explicit_safe_addresses_are_proposed_and_manual_edits_survive(self):
        d = self.dialog("https://example.com에서 (https://www.python.org/). https://example.com")
        self.assertEqual(d.proposal().sites, ("https://example.com", "https://www.python.org/"))
        self.assertFalse(d.proposal().start_on_target)
        d.goal.set_text("https://example.org/news를 열어 줘")
        self.assertEqual(d.sites.get_text(), "https://example.org/news")
        self.assertTrue(d.proposal().start_on_target)
        d.sites.set_text("https://example.net")
        d.goal.set_text("https://example.com/ 변경")
        self.assertEqual(d.proposal().sites, ("https://example.net",))
        d.sites.set_text("")
        d.goal.set_text("https://example.org/ 변경")
        self.assertFalse(d.sites.get_text())
        self.focus.assert_not_called()

    def test_candidates_reject_sensitive_and_local_targets_without_fetching(self):
        d = self.dialog("http://example.com https://127.0.0.1 https://localhost/ https://service.local "
                        "https://u:p@example.com/ https://example.com/login https://example.com?token=abc "
                        "https://example.com?session=123 https://example.com/file.zip https://[::1]/")
        self.assertFalse(d.sites.get_text())
        with self.assertRaisesRegex(ValueError, "live_target_required"):
            d.proposal()
        d.goal.set_text(" ".join(f"https://www{i}.example.org/" for i in range(12)))
        self.assertEqual(len(d.proposal().sites), 8)

    def test_map_loads_once_suggests_an_app_and_does_not_grant_it(self):
        d = self.dialog("크롬에서 화면을 확인해 줘")
        self.listing.return_value = self.items
        d._mapped()
        self.wait_for_picker(d)
        d._mapped()
        self.listing.assert_called_once_with(strict=True)
        first = d.window_list.get_children()[0].get_children()[0]
        self.assertIn("Google Chrome", first.get_label())
        self.assertIn("목표와 일치", first.get_label())
        self.assertFalse(any(box.get_active() for box, _ in d.window_checks))
        self.focus.assert_not_called()
        first.set_active(True)
        self.assertTrue(d.proposal().start_on_target)
        self.assertFalse(d.proposal().browser)
        d.goal.set_text("계산기에서 확인해 줘")
        self.assertIn("Calculator", d.window_list.get_children()[0].get_children()[0].get_label())
        self.assertEqual([w.window for w in d.proposal().windows], [201])
        d.window_checks[2][0].set_active(True)
        self.assertFalse(d.proposal().start_on_target)

    def test_refresh_preserves_only_exact_grants_and_explicit_launch_selection(self):
        d = self.dialog()
        d.show_windows(self.items)
        d.window_checks[1][0].set_active(True)
        d.show_windows(list(reversed(self.items)), select=self.items[2])
        self.assertEqual({w.window for w in d.proposal().windows}, {201, 202})
        recycled = dict(self.items[1], pid=935)
        d.show_windows([recycled, self.items[2]])
        self.assertEqual([w.window for w in d.proposal().windows], [202])
        self.assertTrue(d.proposal().start_on_target)
        d.practice.set_active(True)
        self.assertFalse(d.proposal().start_on_target)
        d.show_windows([recycled], select=(101, "org.test.app1", 201))
        self.assertFalse(d.proposal().windows)

    def test_explicitly_opened_app_is_first_without_becoming_a_grant(self):
        d = self.dialog("계산기 확인")
        app = self.items[1]
        d.show_windows(self.items, preferred=(app["pid"], app["bundle"]))
        rows = d.window_list.get_children()
        self.assertIn("Google Chrome", rows[0].get_children()[0].get_label())
        self.assertIn("목표와 일치", rows[1].get_children()[0].get_label())
        self.assertFalse(any(box.get_active() for box, _ in d.window_checks))
        with self.assertRaisesRegex(ValueError, "live_target_required"):
            d.proposal()

    def test_focus_button_selects_only_after_success_and_reports_failures(self):
        d = self.dialog()
        d.show_windows(self.items)
        box, item = d.window_checks[1]
        confirm = d._focus_buttons[box]
        self.assertIn("선택", confirm.get_label())
        self.focus.return_value = {"ok": False, "error": "accessibility_required"}
        confirm.clicked()
        self.wait_for_picker(d)
        self.assertIn("손쉬운 사용", d.info.get_text())
        self.assertFalse(box.get_active())
        self.focus.return_value = {"ok": True}
        confirm.clicked()
        self.wait_for_picker(d)
        self.assertTrue(box.get_active())
        self.assertEqual([w.window for w in d.proposal().windows], [item["window"]])
        self.assertEqual(self.focus.call_args.args[1].window, item["window"])

    def test_helper_errors_explain_unavailable_windows(self):
        d = self.dialog()
        self.listing.side_effect = ValueError("window_adapter_unavailable")
        d.load_windows.clicked()
        self.wait_for_picker(d)
        self.assertIn("창 제어 도구", d.window_list.get_children()[0].get_text())
        self.assertFalse(d.window_checks)
