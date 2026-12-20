"""Constraints shared by the macOS controls, MCP discovery, and provider adapters."""
import json
import os
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from skydive import agent, automatic, claude_media, codex_media, drivers, frame_media, profiles, vibe
from skydive.identity import badge, color


class RoutingTests(TestCase):
    def test_choices_are_unique_and_public_capabilities_never_include_account_paths(self):
        rows = vibe.CHOICES
        self.assertEqual(len(rows), len({(r["agent"], r["model"], r["account"]) for r in rows}))
        self.assertEqual({r["id"] for r in rows}, set(drivers.AGENTS))
        public = agent.call("skydive_capabilities", {})["profiles"]
        self.assertEqual(public, [r for r in rows if r["id"] != "local"])
        self.assertEqual({r["id"] for r in public}, set(automatic.AVAILABLE))
        for row in rows:
            self.assertEqual(set(row), {"id", "name", "agent", "model", "account"})
            self.assertNotRegex(row["name"], r"@|/|\\")
            self.assertEqual(badge(row["id"]), row["agent"])
            self.assertEqual(badge(row["name"]), row["agent"])
            self.assertEqual(color(row["id"]), color(row["agent"]))
            self.assertEqual(badge("atlas.skydive_task_1." + row["id"]), row["agent"])
        self.assertEqual(badge("Neon High 2"), "Gemini")
        self.assertEqual(badge("Ollama · Qwen3-VL"), "Qwen")
        self.assertEqual(badge("atlas.skydive_task_6.Helium"), "Gemini")

    def test_model_and_login_are_resolved_independently(self):
        with patch.object(drivers, "profile_root", return_value=Path("/mock")), \
                patch.object(Path, "is_dir", return_value=True):
            for key in profiles.GEMINI:
                row = profiles.CATALOG[key]
                argv, _ = drivers.command(key)
                self.assertEqual(argv[3], "/mock/gemini-first" if row.account == "계정 1" else "/mock/gemini-second")
                self.assertEqual(argv[-1], "gemini-helium-xhigh" if row.model == "Helium XHigh" else "gemini-4-neon-high")
            for key in profiles.CLAUDE:
                row = profiles.CATALOG[key]
                argv, env = drivers.command(key)
                self.assertEqual(env["CLAUDE_CONFIG_DIR"],
                                 "/mock/claude-personal" if row.account == "개인" else "/mock/claude-team")
                if row.model_id:
                    self.assertEqual(argv[argv.index("--model")+1], row.model_id)
                else:
                    self.assertNotIn("--model", argv)
            for key in profiles.CODEX:
                argv, _ = drivers.command(key)
                if key == "codex":
                    self.assertNotIn("--model", argv)
                else:
                    self.assertEqual(argv[argv.index("--model")+1], profiles.CATALOG[key].model_id)
                    self.assertIn("--ephemeral", argv)
                    self.assertIn("read-only", argv)

    def test_missing_login_never_inherits_a_different_claude_slot(self):
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR="/mock/other"), \
                patch.object(Path, "is_dir", return_value=False):
            for key in profiles.CLAUDE:
                if profiles.CATALOG[key].account == "팀":
                    with self.assertRaisesRegex(ValueError, "profile_missing"):
                        drivers.command(key)
                else:
                    self.assertNotIn("CLAUDE_CONFIG_DIR", drivers.command(key)[1])

    def test_explicit_models_are_verified_in_text_and_frame_planners(self):
        key = "claude-personal-opus-5-5"
        usage = {"claude-sonnet-5-5": {}}
        result = dict(type="result", subtype="success", result="wrong", modelUsage=usage)
        with patch("skydive.drivers.subprocess.Popen") as launch:
            proc = launch.return_value
            proc.returncode = 0
            proc.communicate.return_value = json.dumps(result).encode(), b""
            with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                drivers.run_cli(key, "test")
            self.assertEqual(drivers.last_model(), "")
            proc.communicate.return_value = b"wrong", b"model: gpt-6-luna\n"
            with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                drivers.run_cli("codex-gpt-6.3-astra", "test")
            self.assertEqual(drivers.last_model(), "")
        auth = dict(loggedIn=True, authMethod="claude.ai", apiProvider="firstParty", subscriptionType="pro")
        item = dict(type="assistant", message=dict(model=next(iter(usage)), content=[dict(type="text", text="wrong")]))
        raw = "\n".join(json.dumps(row) for row in [item, result]).encode()
        with patch.object(claude_media, "_run", side_effect=[(0, json.dumps(auth).encode()), (0, raw)]):
            with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                frame_media.ask(key, "test", None, Event())

    def test_codex_route_stays_pinned_across_an_inflight_job(self):
        key = "codex-gpt-6.2-sol"
        with patch.object(codex_media, "_Server") as server, codex_media.job():
            launch = server.return_value
            launch.ask.return_value = "answer", "gpt-6.2-sol"
            launch.proc.poll.return_value = None
            frame_media.ask(key, "test", None, Event())
            self.assertEqual(launch.ask.call_args.args[2], "gpt-6.2-sol")
            with self.assertRaisesRegex(ValueError, "subscription_login_required"):
                frame_media.ask("codex", "test", None, Event())
            launch.ask.assert_called_once()
        with patch.object(codex_media, "_Server") as server:
            server.return_value.ask.return_value = "wrong", "gpt-6-luna"
            with self.assertRaisesRegex(ValueError, "model_not_confirmed"):
                frame_media.ask(key, "test", None, Event())
