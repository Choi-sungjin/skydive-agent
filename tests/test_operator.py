"""Local, non-interactive planner and identity tests."""
import os
from unittest import TestCase
from unittest.mock import patch

from skydive.agent import call
from skydive.commands import Plan
from skydive.drivers import ask, command
from skydive.engine import Engine
from skydive.identity import badge, color
from skydive.mcp import Session
from skydive.agent import TOOLS


class OperatorTests(TestCase):
    def test_badges(self):
        for name, expected in (("claude-personal", "Claude 1"), ("Claude 팀", "Claude 2"),
                               ("gemini-second", "Gemini 2"), ("Antigravity 1", "Gemini 1"),
                               ("atlas.skydive_task_3", "Atlas 3"),
                               ("atlas.skydive_task_1.gemini-second", "Gemini 2"), ("Codex-2026", "Codex"),
                               ("UnknownProviderWithLongName", "UnknownP")):
            self.assertEqual(badge(name), expected)
            self.assertLessEqual(len(badge(name)), 8)
        self.assertNotEqual(color("Claude 1"), color("Claude 2"))

    def test_provider_output_is_untrusted(self):
        with patch("skydive.drivers.run_cli") as model:
            model.return_value = '{"answer":"yes"}'
            self.assertEqual(ask("codex", "test"), "yes")
            model.return_value = '{"app":"calculator","action":"calculate","text":"13+2"}'
            self.assertEqual(ask("codex", "test"), Plan("calculator", "calculate", "13+2"))
            for bad in ['{"app":"editor","action":"open","approve":true}',
                        '{"app":"browser","action":"open","text":"http://localhost"}',
                        '{"app":"editor","action":"open","action":"hide"}', '["rm"]']:
                model.return_value = bad
                with self.assertRaises(ValueError):
                    ask("codex", "test")

    def test_planner_does_not_inherit_billing_key(self):
        with patch.dict(os.environ, OPENAI_API_KEY="example"):
            args, env = command("codex")
            self.assertIn("read-only", args)
            self.assertNotIn("OPENAI_API_KEY", env)

    def test_stopped_or_stale_never_reaches_native_tool(self):
        owner = Engine()
        with patch("skydive.engine.native") as native:
            self.assertEqual(owner.perform(Plan("calculator", "press", index=1, snapshot="7"*64))["error"],
                             "stale_snapshot")
            owner.stopped.set()
            self.assertEqual(owner.perform(Plan("calculator", "open"))["error"], "cancelled")
            native.assert_not_called()

    def test_video_proposal_never_captures_until_reviewed(self):
        with patch("skydive.agent.request", return_value={"ok": True}) as send:
            call("skydive_video", {"app": "calculator", "agent": "reader"})
            self.assertEqual(send.call_args[0][0]["command"], {"action": "video", "app": "calculator"})
            with self.assertRaises(ValueError):
                call("skydive_video", {"app": "browser"})

    def test_mcp_label_from_client_name(self):
        session = Session(TOOLS, call)
        session.handle(dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
            protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name="Codex Desktop", version="1"))))
        session.handle(dict(jsonrpc="2.0", method="notifications/initialized"))
        with patch("skydive.agent.request", return_value={"ok": True}) as send:
            session.handle(dict(jsonrpc="2.0", id=2, method="tools/call", params=dict(
                name="skydive_control", arguments=dict(app="calculator", action="inspect"))))
            self.assertEqual(send.call_args[0][0]["agent"], "Codex-Desktop")
