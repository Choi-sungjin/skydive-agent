"""Opt-in isolated Chrome exercise. Every agent chooses its own next action."""
import json
from pathlib import Path
import secrets
import sys
from time import monotonic
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROFILES = ("codex", "claude-personal", "claude-team", "grok", "ollama",
            "gemini-first", "gemini-second", "gemini-helium-xhigh", "gemini-helium-xhigh-2")


def exercise(profile, position=None):
    from skydive.live_scope import live_goal
    from skydive.engine import Engine
    from skydive.live_browser import LiveBrowser
    engine = Engine()
    phrase = f"하늘 {secrets.randbelow(899)+100}"
    direction = position or secrets.choice(["right","center"])
    job = live_goal(dict(planner=profile, goal=(
        "Use the local practice browser. Type exactly the phrase given in the context into its input and press 확인. "
        "Move the confirmed text to the requested position. Refresh once, check that your text and its position "
        "survived the reload, then finish. Do not use any public sites."),
        context=f"Phrase: {phrase}\nPosition: {direction}", limit=10))
    started = monotonic()
    observations = []
    original = LiveBrowser.perform

    def check(browser, *args, **kwargs):
        reply = original(browser, *args, **kwargs)
        if reply.get("refreshed"):
            # Only inspect the terminal condition. Never feed expected values back to the planner.
            verified = browser._page.evaluate("""() => {
                const r = document.getElementById('phrase').getBoundingClientRect();
                const b = document.getElementById('board').getBoundingClientRect();
                const x = ((r.left + r.width/2) - b.left)/b.width;
                return {phrase:document.getElementById('phrase').textContent,
                        alignment:x>.6?'right':x<.4?'left':'center'};
            }""")
            observations.append(dict(phrase_match=verified["phrase"] == phrase,
                                     position_match=verified["alignment"] == direction,
                                     observed_position=verified["alignment"]))
        return reply

    def progress(state):
        if state["phase"] in ("acting","retry"):
            print(profile, round(monotonic()-started,1), state["step"],state["action"],state["phase"],flush=True)

    try:
        with patch.object(LiveBrowser,"perform",check):
            receipt = engine.perform(job,progress=progress)
        ok = bool(receipt.get("ok") and observations and observations[-1]["phrase_match"]
                  and observations[-1]["position_match"] and receipt.get("refreshed")
                  and receipt["placement"]["confirmed"] and receipt["placement"]["horizontal"] == direction)
        print(json.dumps(dict(profile=profile, verified=ok, direction=direction,
                              observation=observations[-1] if observations else None,
                              seconds=round(monotonic()-started,1), **{key: receipt.get(key) for key in
            ("model","settings","transport","turns","video_clips","error","steps")})),flush=True)
        return ok
    finally:
        engine.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", nargs="+", required=True, choices=PROFILES)
    parser.add_argument("--position", choices=["center","right"])
    options = parser.parse_args()
    if not __debug__:
        raise SystemExit("Read docs/verification.md. Use --live followed by the exact profile names.")
    failed = []
    for name in options.live:
        try:
            if exercise(name, options.position):
                continue
        except Exception as exc:
            print(name,type(exc).__name__,flush=True)
        failed.append(name)
    print("failed",failed)
    raise SystemExit(bool(failed))
