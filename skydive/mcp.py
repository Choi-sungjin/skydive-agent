"""Local MCP tools over newline-delimited JSON-RPC. No GTK or network listener."""
import json
import sys
import re
from collections import deque


VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
MAX_LINE = 64 * 1024


def _error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _reject_constant(_):
    raise ValueError("invalid JSON number")


class Session:
    def __init__(self, tools, call):
        self.tools = tools
        self.names = {tool["name"] for tool in tools}
        self.call = call
        self.version = None
        self.ready = False
        self.recent_calls = deque(maxlen=256)

    def handle(self, message):
        # Only the March 2025 revision requires receiving JSON-RPC batches.
        if (isinstance(message, list) and self.version == "2025-03-26"
                and 1 <= len(message) <= 16):
            return [r for m in message if (r := self._request(m)) is not None] or None
        return self._request(message)

    def _request(self, message):
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)
                or message.keys() - {"jsonrpc", "id", "method", "params"}):
            return _error(None, -32600, "Invalid request")
        method = message["method"]
        params = message.get("params", {})
        if "id" not in message:
            # Notifications never dispatch tools, even when named tools/call.
            if (method == "notifications/initialized" and self.version
                    and isinstance(params, dict)):
                self.ready = True
            return None

        ident = message["id"]
        if type(ident) not in (str, int):
            return _error(None, -32600, "Invalid request ID")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            return _error(ident, -32602, "Invalid params")
        if method == "ping":
            result = {}
        elif method == "initialize":
            if self.version:
                return _error(ident, -32600, "Already initialized")
            version = params.get("protocolVersion")
            info = params.get("clientInfo")
            if (not isinstance(version, str) or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(info, dict) or not isinstance(info.get("name"), str)
                    or not isinstance(info.get("version"), str)):
                return _error(ident, -32602, "Invalid initialize params")
            self.client = re.sub(r"[^a-zA-Z0-9가-힣_.-]", "-", info["name"]).strip("_.-")[:40] or "mcp"
            self.version = version if version in VERSIONS else VERSIONS[-1]
            result = {
                "protocolVersion": self.version,
                "serverInfo": {"name": "skydive", "version": "1.0.0"},
                "capabilities": {"tools": {"listChanged": False}},
            }
        elif not self.ready:
            return _error(ident, -32002, "Complete MCP initialization first")
        elif method == "tools/list":
            if params.get("cursor") is not None:
                return _error(ident, -32602, "Invalid cursor")
            result = {"tools": self.tools}
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if (not isinstance(name, str) or name not in self.names
                    or not isinstance(arguments, dict)
                    or params.keys() - {"name", "arguments", "_meta"}):
                return _error(ident, -32602, "Unknown tool or invalid params")
            # A transport retry must not enqueue a second proposal.
            if ident in self.recent_calls:
                return _error(ident, -32600, "Duplicate tool request ID")
            self.recent_calls.append(ident)
            try:
                if name in ("skydive_task", "skydive_control", "skydive_video", "skydive_mission", "skydive_live"):
                    arguments = {"agent": self.client, **arguments}
                data = self.call(name, arguments)
                if not isinstance(data, dict) or type(data.get("ok")) is not bool:
                    return _error(ident, -32603, "Invalid tool response")
                content = json.dumps(data, ensure_ascii=False, allow_nan=False)
            except ValueError:
                return _error(ident, -32602, "Invalid arguments. Check tools/list for the schema.")
            except Exception:
                # Keep exception text, paths, and input data out of the protocol.
                return _error(ident, -32603, "Tool unavailable")
            result = {"content": [{"type": "text", "text": content}],
                      "isError": not data["ok"]}
            if self.version >= "2025-06-18":
                result["structuredContent"] = data
        else:
            return _error(ident, -32601, "Method not found")
        return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(source, sink, tools, call):
    session = Session(tools, call)
    while line := source.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            # Discard the entire frame so no suffix becomes a second request.
            while line and not line.endswith(b"\n"):
                line = source.readline(MAX_LINE + 1)
            reply = _error(None, -32600, "Message exceeds 64 KiB")
        else:
            try:
                message = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object,
                                     parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                reply = _error(None, -32700, "Parse error")
            else:
                reply = session.handle(message)
        if reply is not None:
            sink.write(json.dumps(reply, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")
            sink.flush()


def main():
    from .agent import TOOLS, call

    try:
        serve(sys.stdin.buffer, sys.stdout.buffer, TOOLS, call)
    except BrokenPipeError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
