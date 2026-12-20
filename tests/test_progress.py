"""Regression tests for mission setup and planner evidence."""
from contextlib import redirect_stdout
from io import StringIO
from unittest import TestCase
from unittest.mock import patch
import json
import os
import subprocess
import tempfile

from skydive.agent import main, call
from skydive.goals import mission
from skydive.inbox import Inbox
from skydive.safety import Gate
from skydive.ipc import Server
from skydive.identity import badge


class Tests(TestCase):
    def test_cli_and_atlas_cannot_hide_choice_of_provider_or_video(self):
        gate = Gate()
        gate.ready()
        desk = Inbox(gate, ["workspace"])
        out = StringIO()
        args = ["run-agent", "mission", "--planner", "gemini-helium-xhigh-2",
                "--source", "https://www.python.org/", "--require", "파이썬", "--motion-test"]
        with patch("skydive.agent.request", side_effect=desk.handle), patch("sys.argv",args), \
                patch("skydive.agent.read_stdin", return_value="개발 환경"), redirect_stdout(out):
            self.assertEqual(main(), 0)
        ticket, = desk.pending()
        self.assertEqual(ticket.command.planner, "gemini-helium-xhigh-2")
        self.assertTrue(ticket.command.motion_test)
        self.assertEqual(ticket.command.required, ("파이썬",))
        self.assertIn("Gemini · Helium XHigh · 계정 2",ticket.command.describe())
        key = json.loads(out.getvalue())["request_id"]
        self.assertTrue(desk.claim(ticket))
        desk.update(ticket, dict(step=1,phase="watching",clips=1))
        with patch("skydive.agent.request", side_effect=desk.handle):
            result = call("skydive_result", {"request_id":key})["request"]
        self.assertEqual(result["progress"]["clips"], 1)
        self.assertNotIn("개발 환경", str(result))
        self.assertEqual(badge(ticket.command.planner), "Gemini")

    def test_atlas_mission_is_shared_but_does_not_auto_approve(self):
        gate = Gate()
        gate.ready()
        desk = Inbox(gate, ["workspace"])
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, patch.dict(os.environ, XDG_RUNTIME_DIR=tmp):
            server = Server(desk.handle).start()
            try:
                data = dict(goal="Public summary",planner="gemini-helium-xhigh",
                            sources=["https://example.com/"])
                result = subprocess.check_output(["./run-agent","atlas","workspace_mission"],
                                                 input=json.dumps(data).encode(),timeout=10)
                self.assertNotIn("request_id",json.loads(result))
                item, = desk.pending()
                self.assertEqual(item.command, mission(data))
                self.assertEqual(item.state, "pending")
                self.assertTrue(item.atlas)
            finally:
                server.close()

    def test_limit_instructions(self):
        for request, single in [("한 페이지",True), ("한쪽",True), ("11쪽",False),
                                ("1장",True), ("a single-page note",True), ("21 pages",False)]:
            self.assertEqual(mission(dict(planner="codex",goal=request)).one_page,single)


class PlannerTests(TestCase):
    def test_small_model_only_sees_useful_shapes(self):
        from skydive.decisions import local_contract
        state = dict(verified=["pdf"], created=["pdf"], outputs=["pdf","finder"],
                     sources={1:"https://example.com/"}, read_sources={1:{"title":"Test"}},
                     allowed=["read","focus","reveal","blocked","observe"], motion="off",
                     last_action={"action":"pdf"}, error=None)
        _, schema = local_contract(state)
        actions = {a["properties"]["action"]["enum"][0]:a for a in schema["anyOf"]}
        self.assertEqual(set(actions), {"reveal","blocked"})
        self.assertEqual(actions["reveal"]["properties"]["kind"]["enum"], ["pdf"])
        self.assertEqual(actions["reveal"]["required"], ["action","kind"])

    def test_approved_destination_can_use_a_visible_link(self):
        from skydive.browser import Browser
        from threading import current_thread
        from unittest.mock import Mock
        browser = Browser()
        browser._owner = current_thread()
        browser._page = Mock()
        browser._page.is_closed.return_value = False
        browser._view = {"url":"https://example.com/", "rows":[
            {"role":"link", "href":"https://example.com/news/"}]}
        browser._snapshot = "expected-revision"
        self.assertIsNone(browser.link_to("https://example.com/elsewhere/"))
        self.assertEqual(browser.link_to("https://example.com/news/"),
                         dict(index=1, snapshot="expected-revision"))


class PreflightTests(TestCase):
    def test_no_model_billing_or_file_when_vision_prerequisites_missing(self):
        from skydive.engine import Engine
        run = mission(dict(planner="gemini-helium-xhigh", goal="test"))
        with patch("skydive.engine.mission_preflight", return_value="video_setup_required"), \
                patch("skydive.mission.Run") as controller:
            updates = []
            result = Engine().perform(run, progress=updates.append)
            self.assertEqual(updates[0]["clips"], 0)
            self.assertEqual(updates[0]["verified"], [])
            self.assertEqual(result["error"], "video_setup_required")
            controller.assert_not_called()
