"""Opt-in, one provider at a time, with fresh browser and documents per job."""
import argparse
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(name, alternate):
    from skydive.engine import Engine
    from skydive.goals import mission
    from skydive.agent import fields, submit
    from unittest.mock import patch
    from skydive.inbox import Inbox
    from skydive.safety import Gate
    output = "pdf" if alternate else "note"
    noun = "PDF" if alternate else "TextEdit note"
    source = "https://example.com/"
    scope = mission(dict(
        planner=name, goal=f"Read source 1. Write a brief two-line English {noun} explaining what Example Domain is for. "
        "Use the exact title Example Domain. Select the file in Finder, then finish.",
        sources=[source], outputs=[output, "finder"], required=["Example Domain"]))
    engine = Engine()
    gate = Gate()
    gate.ready()
    desk = Inbox(gate, engine.apps)
    start = monotonic()

    def log(update):
        if update["phase"] in ("acting", "retry"):
            print(name, round(monotonic()-start,1), update["step"], update["action"],update["phase"], flush=True)
        desk.update(ticket, update)

    try:
        # Only allow this opt-in fixture on an isolated desk without any live socket.
        with patch("skydive.agent.request", side_effect=desk.handle):
            submit(scope, "live-test")
        ticket, = desk.pending()
        if fields(ticket.command) != scope.wire() or not desk.claim(ticket):
            raise ValueError("unexpected_scope")
        data = engine.perform(ticket.command, progress=log)
        desk.complete(ticket, data)
        ok = (ticket.state == "success" and set(data["verified"]) == {output, "finder"}
              and data["video_clips"] >= 2 and len(data["routes"]) >= 1)
        if ok and output == "note":
            file = Path.home() / ".local/share/skydive-agent/missions" / data["artifacts"][output]
            contents = file.read_text(encoding="utf-8")
            ok = "Example Domain" in contents and source in contents
        print(json.dumps({k: data.get(k) for k in ("planner", "model", "settings", "turns", "verified",
                         "video_clips", "error", "steps")}, ensure_ascii=False), flush=True)
        return ok
    finally:
        engine.close()


def main():
    from skydive.goals import PLANNERS
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", required=True, nargs="+", choices=PLANNERS)
    parser.add_argument("--pdf-first", action="store_true")
    opts = parser.parse_args()
    failures = []
    for n, name in enumerate(opts.live):
        try:
            if run(name, (n + opts.pdf_first) % 2):
                continue
        except Exception as exc:
            print(name, type(exc).__name__, flush=True)
        failures.append(name)
    print("failed", failures)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
