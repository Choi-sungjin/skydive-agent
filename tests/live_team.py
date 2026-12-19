"""Opt-in subscription test: seven real model calls, only fixed Calculator actions."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    if sys.argv[1:] != ["--live-calculator"] or not __debug__:
        raise SystemExit("Read the usage notes before opting into the live model test.")
    from skydive.engine import Engine
    from skydive.drivers import AGENTS, ask
    from skydive.commands import Plan
    from skydive.agent import fields, call
    from skydive.identity import badge
    from skydive.inbox import Inbox
    from skydive.ipc import Server
    from skydive.safety import Gate
    names = ["codex", "claude-personal", "claude-team", "gemini-first", "gemini-second", "grok", "muse-glimmer-1.5", "ollama-vl"]
    with TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"] = tmp
        engine = Engine()
        gate = Gate()
        gate.ready()
        desk = Inbox(gate, engine.apps)
        server = Server(desk.handle).start()
        ok = []
        try:
            for i, name in enumerate(names):
                expr = f"{21+i}+{4+i}"
                try:
                    response = ask(name, f"계산기에서 {expr} 계산")
                    if response != Plan("calculator", "calculate", expr):
                        raise ValueError("unexpected plan")
                    payload = dict(name="skydive_control", arguments={**fields(response), "agent": name})
                    reply = json.loads(subprocess.check_output(
                        [ROOT / "run-agent", "json"], input=json.dumps(payload).encode(), timeout=6))
                    item, = desk.pending()
                    if item.command != response or item.agent != name or not desk.claim(item):
                        raise ValueError("unexpected ticket")
                    desk.complete(item, engine.perform(response, AGENTS[name]))
                    actual = call("skydive_result", {"request_id": reply["request_id"]})["request"]
                    result = actual["result"]
                    passed = (actual["state"] == "success" and result["display"] == str(25 + 2*i)
                              and result["pointer"]["agent"] == badge(AGENTS[name]))
                    print(name, expr, result["display"], result["pointer"]["agent"], passed, flush=True)
                    ok.append(passed)
                except Exception as exc:
                    print(name, type(exc).__name__, flush=True)
                    ok.append(False)
        finally:
            server.close()
            engine.close()
        return 0 if all(ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
