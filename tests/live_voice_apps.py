"""Opt-in voice-to-action test against a public web page and native macOS apps."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from speech_fixture import dictate  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402

PUBLIC = "https://www.python.org/about/"


def exercise(profile, spoken):
    with cleanup_test_results() as windows:
        success = _exercise(profile, spoken)
    print(json.dumps({"cleanup": windows}), flush=True)
    return success and windows["ok"]


def _exercise(profile, spoken):
    from skydive import frame_media
    from skydive.live_scope import live_goal
    from skydive.engine import Engine
    from skydive.artifacts import Workspace, _native
    from skydive.live_browser import LiveBrowser
    from skydive.inbox import Inbox
    from skydive.safety import Gate
    from skydive.agent import submit
    # Only these known public windows may be sent in this opt-in fixture.
    request = live_goal(dict(goal=spoken, planner=profile, sites=[PUBLIC], browser=True,
                             frames=profile in frame_media.PROFILES, documents=True, limit=12))
    engine = Engine()
    started = time.monotonic()
    gate = Gate()
    gate.ready()
    desk = Inbox(gate, engine.apps)
    seen = []
    perform = LiveBrowser.perform
    selected = []
    reveal = Workspace.reveal

    def verify_selection(workspace, kind):
        result = reveal(workspace, kind)
        if result.get("ok") and result.get("selected") and result.get("verified"):
            selected.append(kind)
        return result

    def check(browser, action, **kwargs):
        if action == "open" and kwargs.get("text") != PUBLIC:
            raise ValueError("outside_public_fixture")
        result = perform(browser, action, **kwargs)
        if result.get("ok") and action in ("open", "inspect"):
            if result["url"] != PUBLIC:
                raise ValueError("outside_public_fixture")
            # Compare the rendered source and note only AFTER the final turn.
            seen.append((result["title"], browser._page.locator("h1").first.inner_text(timeout=3000)))
        return result

    def update(s):
        if s["phase"] in ("acting","retry"):
            print(profile,round(time.monotonic()-started,1),s["step"],s["phase"],s["action"],s["clips"],flush=True)
        desk.update(ticket,s)
    try:
        with patch("skydive.agent.request",side_effect=desk.receive):
            submit(request,"voice-test")
        ticket,=desk.pending()
        if ticket.command != request or ticket.command.windows or not desk.claim(ticket):
            raise RuntimeError("wrong_scope")
        with patch.object(LiveBrowser,"perform",check), patch.object(Workspace,"reveal",verify_selection):
            receipt=engine.perform(ticket.command,progress=update)
        desk.complete(ticket,receipt)
        events=receipt.get("video",[])
        apps=[v["app"] for v in events]
        if receipt.get("transport") == "controls":
            apps = [{"note":"editor","pdf":"preview"}.get(s["app"],s["app"])
                    for s in receipt["steps"] if s["ok"] and s["app"] not in ("workspace","finder")]
        back=("editor" in apps and "browser" in apps[apps.index("editor")+1:])
        personal=Path.home()/".local/share/skydive-agent/missions"
        files=receipt.get("artifacts",{})
        note=(personal/files["note"]).read_text() if "note" in files else ""
        exact=any(text.strip() and text.strip().lower() in note.lower() for row in seen for text in row)
        title=exact
        if not exact and note:
            def normalized(s):
                return " ".join(s.strip().casefold().split())
            title=any(normalized(t) and normalized(t) in normalized(note) for row in seen for t in row)
        documents=("pdf" in files and (personal/files["pdf"]).read_bytes().startswith(b"%PDF-")
                   and selected[-1:]==["pdf"] and {"note","pdf","finder"} <= set(receipt.get("verified",[])))
        match = False
        if documents and note:
            pdf_path = personal/files["pdf"]
            match = bool(_native("verify",folder=pdf_path.parent.name,file=pdf_path.name,text=note).get("verified"))
        # Live clips can contain different numbers of consecutive frames.
        clips_ok = receipt.get("transport") == "controls" or (
            bool(events) and all(type(v.get("frames")) is int and v["frames"] >= 2 for v in events))
        success=(ticket.state=="success" and title and documents and match and back and "preview" in apps
                 and clips_ok)
        print(json.dumps(dict(profile=profile,ok=success,title_match=title,exact_title=exact,
            files_checked=documents,pdf_contains_note=match,selected_pdf=selected[-1:]==["pdf"],browser_revisited=back,surfaces=apps,seconds=round(time.monotonic()-started,1),
            **{key:receipt.get(key) for key in ("model","settings","transport","turns","video_clips","error","steps","artifacts")})),flush=True)
        return success
    finally:
        engine.close()


if __name__ == "__main__":
    from skydive.live_scope import LIVE_PLANNERS
    p=argparse.ArgumentParser()
    p.add_argument("--live",nargs="+",choices=LIVE_PLANNERS,required=True)
    names=p.parse_args().live
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"]=tmp
        text=dictate()
        if not all(term in text for term in ("브라우저","사이트","제목","메모","파인더")):
            raise SystemExit("Unexpected transcription")
        print(text,flush=True)
        failures=[]
        for profile in names:
            try:
                if exercise(profile,text):
                    continue
            except Exception as exc:
                print(profile,type(exc).__name__,flush=True)
            failures.append(profile)
        print("failed",failures,flush=True)
        raise SystemExit(bool(failures))
