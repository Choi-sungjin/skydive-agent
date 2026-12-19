"""Explicit movie-only check. Two real model decisions before a local end-watch command."""

import argparse
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from live_native import AVAILABLE, DesktopSession, Engine, Steering, gone  # noqa: E402


def trial(profile):
    session = DesktopSession(profile)
    engine = Engine()
    control = engine.steering = Steering(engine.stopped)
    start = monotonic()
    rounds = decisions = 0
    pids = []

    def update(row):
        nonlocal rounds, decisions
        if row["phase"] == "verified" and row["action"] == "observe":
            rounds += 1
            if rounds == 2:
                control.submit("관찰 종료")
        if row["phase"] == "thinking":
            decisions += 1
            if decisions > 3:
                engine.stopped.set()
            print(profile, "decision", round(monotonic() - start, 2), flush=True)

    try:
        goal = "연속 관찰 Gazebo Sim과 MuJoCo 두 창을 보고 처음과 지금 사이의 변화를 비교해 줘. 관찰만 해."
        receipt = engine.perform(session.prepare(goal), automatic=session, progress=update)
        if session.real_apps:
            pids = [w.pid for w in session.real_apps.bindings.values()]
        video = receipt.get("video", [])
        stats = receipt.get("native", {})
        observations = [
            dict(
                count=x["frames"],
                history=x.get("history_frames"),
                offsets=x.get("source_offsets_ms"),
                range=x["ranges"],
                age=x["age_ms"],
            )
            for x in video
        ]
    finally:
        session.close()
        engine.close()
    closed = session.revoked.is_set() and len(set(pids)) == 2 and all(gone(pid) for pid in pids)
    ok = bool(
        closed
        and receipt["ok"]
        and rounds == 2
        and len(video) == 2
        and not stats.get("verified_moves")
        and (stats.get("updates") or video[-1].get("history_frames", 0) > 0)
        and all(x.get("windows") == ["gazebo", "mujoco"] for x in video)
    )
    print(
        json.dumps(
            dict(
                profile=profile,
                model=receipt.get("model"),
                ok=ok,
                video=observations,
                updates=stats.get("updates"),
                preview=receipt.get("preview_frames"),
                closed=closed,
                error=receipt.get("error"),
            )
        ),
        flush=True,
    )
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", nargs="+", choices=AVAILABLE, required=True)
    args = parser.parse_args()
    results = [trial(name) for name in args.live]
    raise SystemExit(not all(results))
