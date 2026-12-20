"""Read a real public page without supplying its name or window to the planner.

No popup approval, no stored foreground grant, no transcript, no synthetic page.
Use --live to opt into actual provider calls. Stop on focus loss.
"""
import argparse
import json
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from live_native import AVAILABLE, DesktopSession, Engine, LiveBrowser, SITES, Steering, gone  # noqa: E402


def run(profile):
    session = DesktopSession(profile)
    engine = Engine()
    control = engine.steering = Steering(engine.stopped)
    site = secrets.choice(list(SITES))
    url = SITES[site]
    browser = LiveBrowser([url])
    receipt = {}
    pid = 0
    observations = 0
    match = False

    def progress(event):
        nonlocal observations, match
        if event["phase"] == "verified" and event["action"] == "observe":
            observations += 1
            match |= site in control.observation.casefold()
            if observations == 2:
                control.submit("관찰 종료")
        if event["phase"] == "retry" and event["step"] >= 3:
            engine.stopped.set()

    try:
        assert browser.perform("open", text=url, agent="Skydive")["ok"]
        pid = browser.process_id()
        assert browser.bring_front()
        session.pin()
        assert session._pinned[0] and session._pinned[0].pid == pid
        cmd = session.prepare("연속 관찰 지금 보이는 사이트 이름을 영어로 읽어 줘. 관찰만 해 줘.")
        receipt = engine.perform(cmd, automatic=session, progress=progress)
    finally:
        session.close()
        engine.close()
        browser.close()
    closed = gone(pid)
    native = receipt.get("native", {})
    clips = receipt.get("video", [])
    video = len(clips) == 2 and all(
        clip.get("realtime") and clip["windows"] == ["foreground"] and clip["frames"] >= 2 for clip in clips
    )
    ok = bool(receipt.get("ok") and observations == 2 and video and match and closed
              and native.get("apps") == ["foreground"] and not native.get("verified_moves"))
    print(json.dumps(dict(ok=ok, profile=profile, model=receipt.get("model"), error=receipt.get("error"),
                          observations=observations, real_video=video, matched=match, closed=closed,
                          refresh=native.get("visual_refresh"), updates=native.get("updates"))))
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=AVAILABLE, required=True)
    raise SystemExit(not run(parser.parse_args().live))
