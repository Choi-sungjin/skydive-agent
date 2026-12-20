"""Exercise the real GTK selectors without mapping windows or starting a provider."""
from importlib.util import find_spec
from unittest import SkipTest, TestCase, skipUnless
from unittest.mock import patch


def options(combo):
    return [row[0] for row in combo.get_model()]


@skipUnless(find_spec("gi"), "GTK is optional for CLI use")
class ProfilePickerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from skydive import bridge
        from skydive.profile_picker import ProfilePicker
        from skydive.profiles import choices

        if not bridge.Gtk.init_check()[0]:
            raise SkipTest("GTK display unavailable")
        cls.ui = bridge
        cls.picker_type = ProfilePicker
        cls.rows = {row["id"]: row for row in choices(bridge.AGENTS)}

    def picker(self, key, allowed=None):
        picker = self.picker_type(allowed or self.ui.AGENTS, key)
        self.addCleanup(picker.destroy)
        self.assertFalse(picker.get_mapped())
        return picker

    def test_gemini_keeps_compatible_account_and_emits_only_complete_changes(self):
        picker = self.picker("gemini-first")
        self.assertEqual(options(picker.agent).count("Gemini"), 1)
        self.assertNotIn("Helium", options(picker.agent))
        self.assertEqual(len(options(picker.model)), 2)
        self.assertEqual(len(options(picker.account)), 2)
        updates = []
        picker.connect("changed", lambda obj: updates.append(obj.get_active_id()))
        self.assertTrue(picker.account.set_active_id(self.rows["gemini-second"]["account"]))
        self.assertTrue(picker.model.set_active_id(self.rows["gemini-helium-xhigh"]["model"]))
        self.assertEqual(updates, ["gemini-second", "gemini-helium-xhigh-2"])
        self.assertFalse(picker.set_active_id("unknown"))
        self.assertEqual(picker.get_active_id(), "gemini-helium-xhigh-2")
        self.assertTrue(picker.agent.set_active_id(self.rows["local"]["agent"]))
        self.assertFalse(picker.account.get_sensitive())
        self.assertFalse(picker.model.get_sensitive())
        self.assertTrue(picker.agent.set_active_id("Gemini"))
        self.assertEqual(updates[2:], ["local", "gemini-helium-xhigh-2"])

    def test_every_supported_combination_resolves_to_its_existing_id(self):
        picker = self.picker("local")
        self.assertEqual(set(self.rows), set(self.ui.AGENTS))
        for key, row in self.rows.items():
            with self.subTest(key=key):
                for field in ("agent", "model", "account"):
                    combo = getattr(picker, field)
                    self.assertTrue(combo.set_active_id(row[field]))
                    self.assertEqual(len(options(combo)), len(set(options(combo))))
                    self.assertEqual(combo.get_sensitive(), len(options(combo)) > 1)
                self.assertEqual(picker.get_active_id(), key)
                self.assertTrue(picker.set_active_id(key))

    def test_filtered_routes_never_offer_the_cross_product(self):
        allowed = ("gemini-helium-xhigh-2", "gemini-first")
        picker = self.picker(allowed[0], allowed)
        self.assertFalse(picker.agent.get_sensitive())
        self.assertFalse(picker.account.get_sensitive())
        self.assertFalse(picker.set_active_id("gemini-helium-xhigh"))
        self.assertFalse(picker.account.set_active_id(self.rows["gemini-first"]["account"]))
        self.assertTrue(picker.model.set_active_id(self.rows["gemini-first"]["model"]))
        self.assertEqual(picker.get_active_id(), "gemini-first")
        self.assertEqual(options(picker.account), [self.rows["gemini-first"]["account"]])

    def test_manual_scope_and_approval_follow_current_selection(self):
        with patch("subprocess.Popen", side_effect=AssertionError("no devices or providers")):
            for dialog_type in (self.ui.LiveDialog, self.ui.MissionDialog):
                with self.subTest(dialog=dialog_type.__name__):
                    dialog = dialog_type(None, "gemini-first", "화면에서 읽어 줘")
                    self.addCleanup(dialog.destroy)
                    self.assertFalse(dialog.get_mapped())
                    if dialog_type is self.ui.LiveDialog:
                        dialog.sites.set_text("https://example.org/")
                    picker = dialog.planner
                    self.assertFalse(picker.set_active_id("local"))
                    picker.account.set_active_id(self.rows["gemini-second"]["account"])
                    picker.model.set_active_id(self.rows["gemini-helium-xhigh"]["model"])
                    proposal = dialog.proposal()
                    self.assertEqual(proposal.wire()["planner"], "gemini-helium-xhigh-2")
                    self.assertIn("MP4", dialog.notice.get_text())
                    self.assertFalse(dialog.frames.get_active())
                    picker.agent.set_active_id(self.rows["grok"]["agent"])
                    self.assertTrue(dialog.frames.get_active())
                    self.assertNotIn("MP4", dialog.notice.get_text())
                    self.assertEqual(dialog.proposal().wire()["planner"], picker.get_active_id())
                    self.assertEqual(proposal.planner, "gemini-helium-xhigh-2")
