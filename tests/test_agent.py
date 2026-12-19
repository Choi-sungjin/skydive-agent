"""Real local clients and a review queue with no desktop adapters."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skydive import ipc
from skydive.agent import call
from skydive.commands import parse, plan
from skydive.inbox import Inbox, MAX_PENDING, PENDING_SECONDS, RESULT_SECONDS
from skydive.safety import Gate


LAUNCHER = Path(__file__).resolve().parents[1] / "run-agent"
APPS = ("calculator", "editor", "browser")
OPEN = {"app": "calculator", "action": "open"}
REQUEST = {"op": "submit", "agent": "planner", "command": OPEN}


class CommandTests(TestCase):
    def test_example_tasks_and_preview(self):
        self.assertEqual(parse("계산기에서 128+37 계산").text, "128+37")
        self.assertEqual(parse("텍스트 편집기 새 문서에 Skydive 확인 입력").text, "Skydive 확인")
        self.assertEqual(parse("브라우저에서 https://example.com 열기").app, "browser")
        with patch("skydive.agent.request") as send:
            self.assertFalse(call("skydive_preview", OPEN)["executed"])
            self.assertTrue(call("skydive_capabilities", {})["approval_required"])
            send.assert_not_called()

    def test_rejects_invalid_controls_before_queueing(self):
        press = dict(app="browser", action="press", index=1, snapshot="a" * 64)
        self.assertEqual(plan(press).index, 1)
        bad = [
            dict(OPEN, app="unknown"), dict(OPEN, action="new"), dict(OPEN, confirm=True),
            dict(OPEN, index=1), dict(OPEN, text="unrelated"),
            dict(press, snapshot="abc"), dict(press, action="type"),
            dict(app="editor", action="type", text="missing selector"),
            dict(app="calculator", action="calculate", text="1+2+3"),
            *(dict(press, index=i) for i in (True, 0, -1, 257, 1.5)),
            *(dict(app="editor", action="new", text=s)
              for s in ("", " ", "a\nb", "a\x00b", "\u2800", "x" * 1001)),
            *(dict(app="browser", action="open", text=url)
              for url in ("file:///tmp", "http://example.com", "https://name@example.com",
                          "https://example.com:8080", "https://example.com/a b")),
        ]
        with patch("skydive.agent.request") as send:
            for command in bad:
                with self.subTest(command=command), self.assertRaises(ValueError):
                    call("skydive_control", command)
            send.assert_not_called()


class ReviewTests(TestCase):
    def setUp(self):
        self.now = 0
        self.gate = Gate()
        self.gate.ready()
        self.desk = Inbox(self.gate, APPS, clock=lambda: self.now)

    def result(self, receipt, op="result"):
        return self.desk.handle({"op": op, "request_id": receipt["request_id"]})

    def test_expiry_invalidates_the_displayed_ticket_then_retires_its_receipt(self):
        receipt = self.desk.handle(REQUEST)
        item, = self.desk.pending()
        self.now += PENDING_SECONDS
        self.assertFalse(self.desk.claim(item))
        self.assertIsNone(item.command)
        self.assertEqual(self.result(receipt)["request"]["state"], "expired")
        self.now += RESULT_SECONDS
        self.assertEqual(self.result(receipt)["error"], "unknown_request")

    def test_stop_rejects_late_success_and_old_approvals_after_resume(self):
        self.gate.invalidate()
        self.assertEqual(self.desk.handle(REQUEST)["error"], "disarmed")
        self.gate.ready()
        receipts = [self.desk.handle(REQUEST) for _ in range(2)]
        running, waiting = self.desk.pending()
        self.assertTrue(self.desk.claim(running))
        # No intervening poll. Both active and waiting tickets must remain invalid.
        self.gate.invalidate()
        self.gate.ready()
        self.desk.complete(running, {"ok": True})
        self.assertFalse(self.desk.claim(waiting))
        for receipt in receipts:
            self.assertEqual(self.result(receipt)["request"]["state"], "cancelled")
        self.assertTrue(self.desk.handle(REQUEST)["ok"])

    def test_failing_adapter_receipt_cannot_be_overwritten(self):
        # Simulate an adapter that detected a changed screen after review.
        cmd = dict(app="browser", action="press", snapshot="b" * 64, index=2)
        receipt = self.desk.handle(dict(REQUEST, command=cmd))
        item, = self.desk.pending()
        self.assertEqual(item.command.snapshot, cmd["snapshot"])
        self.assertTrue(self.desk.claim(item))
        self.desk.complete(item, {"ok": False, "error": "stale_snapshot"})
        self.desk.complete(item, {"ok": True})
        row = self.result(receipt)["request"]
        self.assertEqual((row["state"], row["error"]), ("failed", "stale_snapshot"))
        self.assertNotIn("result", row)

    def test_capacity_and_withdrawal(self):
        receipts = [self.desk.handle(REQUEST) for _ in range(MAX_PENDING)]
        self.assertEqual(self.desk.handle(REQUEST)["error"], "queue_full")
        self.assertEqual(self.result(receipts[0], "cancel")["request"]["state"], "cancelled")
        self.assertEqual(self.result(receipts[0], "cancel")["error"], "not_pending")
        self.assertTrue(self.desk.handle(REQUEST)["ok"])

    def test_one_reservation_per_atlas_node(self):
        proposal = dict(REQUEST, op="atlas", agent="atlas.skydive_task_1")
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(self.desk.handle, [proposal] * 8))
        self.assertEqual(sum(bool(r.get("duplicate")) for r in replies), 7)
        self.assertEqual({r["request"]["number"] for r in replies}, {1})
        self.assertTrue(all("request_id" not in r for r in replies))
        other = dict(proposal, command={"app": "editor", "action": "open"})
        self.assertEqual(self.desk.handle(other)["error"], "atlas_node_busy")
        item, = self.desk.pending()
        self.desk.reject(item)
        self.assertTrue(self.desk.handle(other)["ok"])


class LocalClientTests(TestCase):
    def setUp(self):
        # Keep the Unix socket path short, even on systems with long temporary paths.
        root = TemporaryDirectory(dir="/tmp")
        self.addCleanup(root.cleanup)
        self.runtime = root.name
        env = patch.dict(os.environ, XDG_RUNTIME_DIR=root.name, HOME=root.name)
        env.start()
        self.addCleanup(env.stop)
        gate = Gate()
        gate.ready()
        self.desk = Inbox(gate, APPS)
        self.server = ipc.Server(self.desk.handle).start()
        self.addCleanup(self.server.close)

    def launch(self, *args, data="", code=0):
        proc = subprocess.run([LAUNCHER, *args], input=data, capture_output=True,
                              encoding="utf-8", cwd=self.runtime, timeout=15)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc.stdout

    def cli(self, *args, **kwargs):
        return json.loads(self.launch(*args, **kwargs))

    def mcp(self, name, arguments):
        messages = [
            {"id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"}}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        ]
        data = "".join(json.dumps(dict(m, jsonrpc="2.0")) + "\n" for m in messages)
        hello, listing, reply = map(json.loads, self.launch("mcp", data=data).splitlines())
        self.assertEqual(hello["result"]["protocolVersion"], "2025-06-18")
        self.assertIn(name, {t["name"] for t in listing["result"]["tools"]})
        self.assertFalse(reply["result"]["isError"])
        return reply["result"]["structuredContent"]

    def test_mixed_clients_share_review_but_keep_private_receipts_separate(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            cli = pool.submit(self.cli, "json", data=json.dumps({
                "name": "skydive_control", "arguments": dict(OPEN, agent="cli")}))
            mcp = pool.submit(self.mcp, "skydive_task",
                              {"instruction": "editor new sample-text", "agent": "writer"})
            atlas = pool.submit(self.cli, "atlas", "skydive_task_1", data="계산기에서 128+37 계산")
        private, writer, shared = cli.result(), mcp.result(), atlas.result()
        self.assertNotEqual(private["request_id"], writer["request_id"])
        self.assertNotIn("request_id", shared)
        self.assertNotIn("sample-text", str(writer))
        items = {t.agent: t for t in self.desk.pending()}
        self.assertEqual(set(items), {"cli", "writer", "atlas.skydive_task_1"})
        self.assertEqual(items["writer"].command.text, "sample-text")
        self.assertEqual(items["atlas.skydive_task_1"].command.text, "128+37")
        self.assertTrue(self.desk.claim(items["cli"]))
        self.assertFalse(self.desk.claim(items["writer"]))
        self.desk.complete(items["cli"], {"ok": True, "message": "private-receipt"})
        self.desk.reject(items["writer"])
        result = self.cli("result", private["request_id"])["request"]
        self.assertEqual(result["state"], "success")
        rejected = self.mcp("skydive_result", {"request_id": writer["request_id"]})
        self.assertEqual(rejected["request"]["state"], "rejected")
        self.assertEqual(self.cli("atlas", "results")["requests"], [shared["request"]])

    def test_wire_rejects_approval_and_duplicate_fields(self):
        self.assertEqual(ipc.request({"op": "approve"})["error"], "invalid_request")
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(self.server.path))
            client.sendall(b'{"op":"status","op":"results"}\n')
            self.assertEqual(ipc.read(client, ipc.REPLY_LIMIT)["error"], "invalid_request")
        self.assertEqual(ipc.request({"op": "status"})["pending"], 0)

    def test_single_desk_and_unavailable_socket(self):
        with self.assertRaises(OSError):
            ipc.Server(self.desk.handle).start()
        self.assertTrue(ipc.request({"op": "status"})["armed"])
        self.server.close()
        self.assertEqual(self.cli("status", code=1)["error"], "desk_unavailable")

    def test_invalid_json_and_oversized_task_do_not_enter_inbox(self):
        duplicate = ('{"name":"skydive_control","arguments":'
                     '{"app":"editor","app":"calculator","action":"open"}}')
        for op, data in (("json", "{"), ("json", duplicate), ("task", "editor new " + "a" * 8192)):
            self.assertFalse(self.cli(op, data=data, code=1)["ok"])
        self.assertEqual(self.desk.pending(), [])
