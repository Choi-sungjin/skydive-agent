import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skydive.config import register_atlas, settings


class ConfigTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(temp.name) / "atlas-map/mcp-servers.json"

    def test_new_registry_and_no_duplicate(self):
        self.assertTrue(Path(settings()["command"]).is_absolute())
        self.assertEqual(register_atlas()["status"], "registered")
        row, = json.loads(self.path.read_bytes())
        self.assertEqual(row["args"], ["mcp"])
        self.assertEqual(row["kind"], "stdio")
        self.assertTrue(row["enabled"])
        self.assertEqual(register_atlas()["status"], "already_registered")
        self.assertEqual(len(json.loads(self.path.read_bytes())), 1)

    def test_append_preserves_other_entries_and_disabled_settings(self):
        self.path.parent.mkdir()
        old = dict(name="local", enabled=False, extra=[1])
        self.path.write_text(json.dumps([old]))
        self.assertTrue(register_atlas()["ok"])
        other, entry = json.loads(self.path.read_bytes())
        self.assertEqual(other, old)
        self.path.write_text(json.dumps([{**entry, "enabled": False}]))
        self.assertFalse(register_atlas()["enabled"])

    def test_refuse_invalid_conflicting_and_linked_registry(self):
        self.path.parent.mkdir()
        self.path.write_text("invalid")
        with self.assertRaises(ValueError):
            register_atlas()
        self.assertEqual(self.path.read_text(), "invalid")
        old = '[{"name":"Skydive Agent","command":"another"}]'
        self.path.write_text(old)
        self.assertFalse(register_atlas()["ok"])
        self.assertEqual(self.path.read_text(), old)
        other = self.path.with_name("original")
        self.path.rename(other)
        self.path.symlink_to(other)
        with self.assertRaises(ValueError):
            register_atlas()
        self.assertEqual(other.read_text(), old)
