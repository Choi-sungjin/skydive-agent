"""Opt-in video-only proof. The generated digits exist only on the isolated canvas."""
from pathlib import Path
import json
import re
import sys
from threading import Event
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(profile):
    from skydive.browser import Browser
    from skydive.direct import DirectVideo
    from skydive.decisions import Planner
    from skydive.acp import HELIUM
    stopped = Event()
    browser = Browser()
    stream = DirectVideo(stopped)
    began = monotonic()
    proof = {"model": profile, "local_caption": False, "local_ocr": False, "attempts": []}
    try:
        with Planner(profile, stopped) as planner:
            assert planner.model == HELIUM
            proof["settings"] = planner.settings
            assert browser.open_workbench("Helium", temporal=True)["ok"]
            for _ in range(3):
                clip = stream.read("browser", pid=browser.process_id(), fresh=True)
                print(stream.metadata, flush=True)
                raw = planner.session.ask(
                    "This is a local visual memory exercise in a silent MP4. Directly watch the video. "
                    "Two different two-digit values, A and B, alternate on the canvas. "
                    "Return only the four digits A followed by B, regardless of which appears first. "
                    "If a value is missing, return RETRY. No tools.", video=clip).strip()
                del clip
                attempt = dict(stream.metadata, matched=False)
                proof["attempts"].append(attempt)
                if not re.fullmatch("[0-9]{4}", raw):
                    continue
                page = browser.perform("inspect", agent="Helium")
                for name, action in (("Entry", "type"), ("Verify", "press")):
                    row, = [r for r in page["elements"] if r["label"] == name]
                    page = browser.perform(action, text=raw if name == "Entry" else "",
                                           index=row["index"], snapshot=page["snapshot"], agent="Helium")
                    assert page["ok"], page.get("error")
                if page["title"] == "Skydive · Verified":
                    attempt.update(matched=True, synthetic_answer=raw)
                    proof.update(ok=True, elapsed_seconds=round(monotonic() - began, 1))
                    print(json.dumps(proof, ensure_ascii=False))
                    return
                row, = [r for r in page["elements"] if r["label"] == "Reset"]
                assert browser.perform("press",index=row["index"],snapshot=page["snapshot"],agent="Helium")["ok"]
        raise RuntimeError("visual exercise not verified")
    finally:
        stream.close()
        browser.close()


if __name__ == "__main__":
    if sys.argv[1:] not in (["--live", "1"], ["--live", "2"]) or not __debug__:
        raise SystemExit("Use --live 1 or --live 2 to send synthetic window video to Gemini Helium XHigh.")
    run("gemini-helium-xhigh" + ("-2" if sys.argv[2] == "2" else ""))
