"""A small prompt-only ACP client. No file, terminal or permission grants."""
import json
import os
import subprocess
import sys


def main():
    prompt = sys.stdin.read()
    args = ["agy", "acp", "--gemini-dir", sys.argv[1], "--app-data-dir", "atlas",
            "--sandbox", "--include-default-customizations=false"]
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    parts = []

    def send(**fields):
        print(json.dumps({"jsonrpc": "2.0", **fields}), file=proc.stdin, flush=True)

    def rpc(number, verb, **inputs):
        send(id=number, method=verb, params=inputs)
        for frame in proc.stdout:
            message = json.loads(frame)
            if "method" in message:
                if "id" in message:
                    send(id=message["id"], error={"code": -32601, "message": "Unavailable"})
                    continue
                change = message.get("params", {}).get("update", {})
                if change.get("sessionUpdate") == "agent_message_chunk":
                    parts.append(change["content"].get("text", ""))
            elif message.get("id") == number:
                if "error" in message:
                    detail = str(message["error"]).lower()
                    raise SystemExit("quota" if "quota" in detail else "auth" if "auth" in detail else "acp_error")
                return message["result"]
        raise SystemExit("acp_closed")

    try:
        rpc(1, "initialize", protocolVersion=1, clientCapabilities={})
        session = rpc(2, "session/new", cwd=os.getcwd(), mcpServers=[])
        reply = rpc(3, "session/prompt", sessionId=session["sessionId"], prompt=[{"type": "text", "text": prompt}])
        if reply.get("stopReason") != "end_turn":
            raise SystemExit("incomplete")
        print("".join(parts))
    finally:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    main()
