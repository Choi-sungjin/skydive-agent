"""No network or screen access. Keep private window grants outside the wire protocol."""
from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import agent, live_scope
from skydive.goals import mission
from skydive.inbox import Inbox
from skydive.safety import Gate
from skydive.mcp import Session


class WireTests(TestCase):
    def test_explicit_mp4_disclosure_for_both_profiles_only(self):
        for name in (*live_scope.PROFILES, "codex", "ollama-vl", "muse-glimmer-1.5"):
            cmd = mission({"goal":"test","planner":name})
            self.assertEqual("MP4" in cmd.describe(), name in live_scope.PROFILES)

    def test_ungrounded_helper_success_rejected(self):
        for outcome in (Mock(stdout=b'{"ok":true,"action":"focus"}',returncode=0),
                        Mock(stdout=b'{"ok":true,"action":"list"}',returncode=1)):
            with patch("skydive.live_scope.subprocess.run",return_value=outcome):
                self.assertFalse(live_scope.native_action("list")["ok"])

    def test_mcp_only_enqueues_private_scope(self):
        gate = Gate()
        gate.ready()
        inbox = Inbox(gate, ["workspace"])
        session = Session(agent.TOOLS, agent.call)
        session.handle(dict(jsonrpc="2.0",id=1,method="initialize",
                            params=dict(protocolVersion="2025-11-25",clientInfo=dict(name="client",version="1"),
                                        capabilities={})))
        session.handle(dict(jsonrpc="2.0",method="notifications/initialized"))
        with patch("skydive.agent.request",side_effect=inbox.receive):
            args = dict(goal="test",sites=["https://example.com/"])
            response = session.handle(dict(jsonrpc="2.0",id=2,method="tools/call",
                                           params=dict(name="skydive_live",arguments=args)))
            self.assertEqual(response["result"]["structuredContent"]["request"]["state"],"pending")
            for bad in [dict(windows=[]),dict(approve=True),dict(planner="unregistered-model")]:
                with self.assertRaises(ValueError):
                    agent.call("skydive_live",dict(args,**bad))
            candidate, = inbox.pending()
            self.assertFalse(candidate.command.windows)
            self.assertEqual(candidate.command.sites,("https://example.com/",))
            self.assertIn("MP4",candidate.command.describe())

    def test_cli_round_trip_and_atlas_only_public(self):
        gate=Gate()
        gate.ready()
        inbox=Inbox(gate,["workspace"])
        with patch("skydive.agent.request",side_effect=inbox.receive), redirect_stdout(StringIO()) as output:
            with patch("sys.argv",["run-agent","live","--site","https://example.com","--limit","9"]), \
                    patch("skydive.agent.read_stdin",return_value="한글 입력 확인"):
                self.assertEqual(agent.main(),0)
            self.assertTrue(json.loads(output.getvalue())["approval_required"])
            with patch("skydive.agent.read_stdin",return_value='{"goal":"other"}'):
                self.assertTrue(agent.atlas("workspace_live")["ok"])
            private, shared=inbox.pending()
            self.assertEqual(private.command.limit,9)
            self.assertEqual(private.command.goal,"한글 입력 확인")
            self.assertTrue(shared.atlas)
            self.assertEqual(shared.command.action,"live")
