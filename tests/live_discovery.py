"""Opt-in check from an empty session. No addresses, windows or interaction script."""

import argparse
import json
from time import monotonic
from urllib.parse import urlsplit

from live_native import AVAILABLE, APPS, DesktopSession, Engine, Steering, gone


def trial(profile):
    goal = (
        "Gazebo Sim, MuJoCo와 Foxglove에서 궁금한 물리 현상을 직접 고르고 실험해 봐. "
        "브라우저에서 관련 공식 문서를 직접 찾아보고 실험과 연결해서 한 문장으로 알려줘. "
        "각 앱에서 무엇을 할지, 어떤 순서로 할지, 어떤 자료를 볼지는 네가 정해."
    )
    session = DesktopSession(profile)
    engine = Engine()
    engine.steering = Steering(engine.stopped)
    start = monotonic()
    decisions = 0

    def update(event):
        nonlocal decisions
        phase = event["phase"]
        if phase == "thinking":
            decisions += 1
            if decisions > 5:
                engine.stopped.set()
        if phase in ("thinking", "verified", "retry"):
            print(profile, round(monotonic() - start, 2), phase, event["action"], flush=True)

    pids = []
    try:
        session.pin()
        result = engine.perform(session.prepare(goal), automatic=session, progress=update)
        if session.real_apps:
            pids = [win.pid for win in session.real_apps.bindings.values()]
        url = session.browser.bound_page() if session.browser and session.browser.active else None
        domain = urlsplit(url).hostname if url else None
        seconds = round(monotonic() - start, 2)
    finally:
        session.close()
        engine.close()
    exited = sum(gone(pid) for pid in set(pids))
    actions = [a["move"] for a in result.get("native", {}).get("verified_moves", ())]
    clips = [item["windows"] for item in result.get("video", ())]
    success = bool(
        result.get("ok")
        and exited == 4
        and domain
        and "browser.open" in actions
        and {action.split(".")[0] for action in actions} == set(APPS)
        and len(clips) >= 2
        and "browser" not in clips[0]
        and set(clips[-1]) == set(APPS)
        and result.get("summary", "").strip()
    )
    print(
        json.dumps(
            dict(
                profile=profile,
                model=result.get("model"),
                ok=success,
                domain=domain,
                actions=actions,
                clips=clips,
                closed=exited,
                error=result.get("error"),
                retries=[s["error"] for s in result.get("steps", []) if "error" in s],
                seconds=seconds,
            )
        ),
        flush=True,
    )
    return success


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=AVAILABLE, nargs="+", required=True)
    args = parser.parse_args()
    results = [trial(profile) for profile in args.live]
    raise SystemExit(not all(results))
