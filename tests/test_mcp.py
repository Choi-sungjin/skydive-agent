from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import Mock

from skydive.mcp import MAX_LINE, serve


TOOLS = [{"name": "skydive_preview", "inputSchema": {"type": "object"}}]
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2024-11-05", "capabilities": {},
    "clientInfo": {"name": "atlas-map", "version": "0.1.0"},
}}
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
CALL = {"jsonrpc": "2.0", "id": "a", "method": "tools/call",
        "params": {"name": "skydive_preview", "arguments": {"app": "calculator", "action": "open"}}}
PING = {"jsonrpc": "2.0", "id": 0, "method": "ping"}


def initialize(version):
    return dict(INIT, params=dict(INIT["params"], protocolVersion=version))


class MCPTests(TestCase):
    def setUp(self):
        self.call = Mock(return_value={"ok": True, "message": "확인"})

    def exchange(self, *messages):
        source = BytesIO(b"".join((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n"
                                  for m in messages))
        sink = BytesIO()
        serve(source, sink, TOOLS, self.call)
        return [json.loads(line) for line in sink.getvalue().splitlines()]

    def test_atlas_stdio_probe(self):
        hello, listing = self.exchange(INIT, READY, LIST)
        self.assertEqual(hello["id"], 1)
        self.assertEqual(hello["result"]["serverInfo"]["name"], "skydive")
        self.assertEqual(hello["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", hello["result"]["capabilities"])
        self.assertEqual(listing, {"jsonrpc": "2.0", "id": 2, "result": {"tools": TOOLS}})
        self.call.assert_not_called()

    def test_new_and_legacy_tool_results(self):
        for version in ("2024-11-05", "2025-06-18", "2025-11-25", "future"):
            hello, reply = self.exchange(initialize(version), READY, CALL)
            negotiated = version if version != "future" else "2025-11-25"
            self.assertEqual(hello["result"]["protocolVersion"], negotiated)
            self.assertEqual(reply["id"], "a")
            result = reply["result"]
            self.assertFalse(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"]), self.call.return_value)
            if negotiated >= "2025-06-18":
                self.assertEqual(result["structuredContent"], self.call.return_value)
            else:
                self.assertNotIn("structuredContent", result)
            self.call.assert_called_once_with("skydive_preview", {"app": "calculator", "action": "open"})
            self.call.reset_mock()

    def test_notifications_are_silent_and_cannot_call_tools(self):
        notify = {"jsonrpc": "2.0", "method": "tools/call", "params": CALL["params"]}
        replies = self.exchange(READY, CALL, INIT, CALL, READY, notify, PING)
        self.assertEqual([r["id"] for r in replies], ["a", 1, "a", 0])
        self.assertEqual(replies[0]["error"]["code"], -32002)
        self.assertEqual(replies[2]["error"]["code"], -32002)
        self.assertEqual(replies[-1]["result"], {})
        self.call.assert_not_called()

    def test_malformed_calls_never_dispatch(self):
        bad = [dict(CALL, id=None), dict(CALL, id=False), dict(CALL, result={}),
               dict(CALL, params=[]), dict(CALL, params={"name": "unknown"}),
               dict(CALL, params=dict(CALL["params"], arguments=[])),
               dict(CALL, params=dict(CALL["params"], confirm=True)),
               dict(CALL, method="tools/confirm")]
        responses = self.exchange(INIT, READY, *bad)[1:]
        self.assertEqual(len(responses), len(bad))
        self.assertTrue(all("error" in r for r in responses))
        self.call.assert_not_called()

    def test_parse_and_size_errors_do_not_desynchronize_stream(self):
        invalid = [b"\xff", b'{"k":0,"k":1}', b"[NaN]", b"[" * 2000,
                   b" " * (MAX_LINE + 1) + json.dumps(CALL).encode()]
        replies = self.exchange(INIT, READY, *invalid, PING)
        self.assertEqual([m["error"]["code"] for m in replies[1:-1]],
                         [-32700, -32700, -32700, -32700, -32600])
        self.assertEqual(replies[-1]["result"], {})
        self.call.assert_not_called()

    def test_tool_errors_are_distinct_from_protocol_errors(self):
        self.call.side_effect = [ValueError("private"), OSError("private"), {"ok": False}, {}]
        replies = self.exchange(INIT, READY, CALL, dict(CALL, id=3), dict(CALL, id=4),
                                dict(CALL, id=5))
        self.assertNotIn("private", str(replies))
        self.assertEqual(replies[1]["error"]["code"], -32602)
        self.assertEqual(replies[2]["error"]["code"], -32603)
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual(replies[4]["error"]["code"], -32603)

    def test_duplicate_tool_request_id_does_not_repeat_a_proposal(self):
        replies = self.exchange(INIT, READY, CALL, CALL)
        self.assertIn("result", replies[1])
        self.assertEqual(replies[2]["error"]["code"], -32600)
        self.call.assert_called_once()

    def test_only_march_revision_allows_batches(self):
        batch = [READY, PING, LIST]
        hello, results = self.exchange(initialize("2025-03-26"), batch)
        self.assertEqual(hello["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual([r["id"] for r in results], [0, 2])
        self.assertIn("error", self.exchange(INIT, batch)[1])
