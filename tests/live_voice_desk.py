"""Opt-in full desk run with Korean audio substituted only at the microphone boundary."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from live_voice_apps import PUBLIC  # noqa: E402
from speech_fixture import synthesize  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402


def run(profile):
    from skydive import voice
    from skydive.bridge import Bridge, Gio, GLib, Gtk
    from skydive.live_scope import live_goal

    packet = synthesize()
    original = voice.Recorder._run
    reads = []

    def synthetic(self, args, timeout, **options):
        if options.get("capture"):
            assert args == [voice.DICTATE, "--capture"]
            reads.append("pcm")
            return packet
        assert "--decode" in args and options["data"] == packet
        reads.append("whisper")
        return original(self, args, timeout, **options)

    audio = dict(voice.status(), native=False, fallback=True, microphone=True, ok=True, error="")
    app = Bridge(audio=audio)
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    app.start_shortcut = lambda: None
    start = time.monotonic()
    job = None
    done = False
    stage = 0

    def tick():
        nonlocal job, stage, done
        try:
            if time.monotonic()-start > 740:
                app.stop()
                raise TimeoutError()
            if not stage:
                assert app.entry.get_mapped() and app.entry.committed() == ""
                assert app.model.set_active_id(profile)
                assert "Whisper" in app.speaker.get_text()
                app.entry.grab_focus()
                app.mic.clicked()
                stage = 1
                return True
            if app.preparing:
                return True
            if stage == 1:
                assert reads == ["pcm","whisper"] and not app.inbox.pending()
                heard = app.entry.committed()
                assert all(term in heard for term in ("브라우저","사이트","제목","메모","PDF","파인더"))
                expected = live_goal(dict(goal=heard, planner=profile, frames=True, sites=[PUBLIC],start_on_target=True,
                                          documents=True, limit=12))
                app.new_live.clicked()
                dialog = app.dialog
                assert dialog.frames.get_active() and dialog.goal.committed() == heard
                dialog.sites.set_text(PUBLIC)
                dialog.documents.set_active(True)
                dialog.limit.set_value(12)
                assert dialog.proposal() == expected
                dialog.response(Gtk.ResponseType.OK)
                job = app.current
                assert job.command == expected and job.state == "pending"
                assert app.apply.get_sensitive() and "프레임 전달" in app.apply.get_label()
                print("PASS · PCM → Whisper → composer → live scope → reviewed request", flush=True)
                app.apply.clicked()
                stage = 2
                return True
            if job.state in ("pending", "running"):
                return True
            result = job.data or {}
            apps = [v["app"] for v in result.get("video",[])]
            assert job.state == "success" and result["ok"] and result["transport"] == "ordered-rgb"
            assert set(result["verified"]) >= {"note", "pdf", "finder"}
            assert "editor" in apps and "browser" in apps[apps.index("editor")+1:] and "preview" in apps
            assert result["pdf_pages"] and app.reveal.get_visible()
            print(json.dumps(dict(profile=profile,model=result["model"], surfaces=apps, seconds=round(time.monotonic()-start,1),
                                  steps=[s["action"] for s in result["steps"]], verified=result["verified"],
                                  artifacts=result["artifacts"])), flush=True)
            done = True
        except Exception:
            traceback.print_exc()
        app.quit()
        return False

    with cleanup_test_results() as windows, patch.object(voice.Recorder,"_run",synthetic), \
            patch.object(voice,"status",return_value=audio):
        GLib.timeout_add(250, tick)
        app.run([])
    print(json.dumps({"cleanup": windows}), flush=True)
    return done and windows["ok"]


if __name__ == "__main__":
    from skydive.frame_media import PROFILES
    if not __debug__:
        raise SystemExit("Run without -O to keep the scope guards.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=PROFILES, required=True)
    profile = parser.parse_args().live
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"] = tmp
        raise SystemExit(0 if run(profile) else 1)
