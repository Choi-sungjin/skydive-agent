"""Explicit live opt-in. No auto-approval mechanism is exposed to installed clients."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOAL = ("먼저 Python과 Rust 공개 페이지를 모두 확인하고, 그다음 로컬 영상 실습에서 번갈아 나오는 "
        "A와 B의 숫자를 A 다음 B 순서로 입력하고 Verify를 누르세요. "
        "두 언어의 특징과 프로젝트별 선택 기준을 한국어로 정리하세요. "
        "한 페이지에 맞도록 제목과 본문 총 350자 이내로 작성하세요. "
        "마지막에 영상으로 확인한 두 값과 검증 결과도 한 줄로 기록하세요. "
        "텍스트 문서 작성 후 Python 페이지로 한 번 돌아가 내용을 대조하고 "
        "같은 내용의 PDF를 만든 뒤 Finder에서 PDF를 선택하세요.")
URLS = ["https://www.python.org/about/", "https://rust-lang.org/"]


def live_run(profile):
    from skydive.bridge import Bridge, GLib, Gio, Gtk
    from skydive.acp import HELIUM
    app = Bridge()
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    passed = False
    start = monotonic()
    last = None
    job = None

    def tick():
        nonlocal job, last, passed
        try:
            if not job:
                app.new_mission.clicked()
                dialog = app.dialog
                dialog.planner.set_active_id(profile)
                dialog.goal.set_text(GOAL)
                for field, url in zip(dialog.sources, URLS):
                    field.set_text(url)
                dialog.motion.set_active(True)
                dialog.required.set_text("Python, Rust")
                dialog.response(Gtk.ResponseType.OK)
                job = app.current
                scope = job.command
                if not (scope.planner == profile and scope.goal == GOAL and scope.motion_test
                        and list(scope.sources) == URLS and scope.outputs == ("note", "pdf", "finder")
                        and scope.required == ("Python","Rust") and app.apply.get_sensitive()):
                    raise RuntimeError("unexpected_scope")
                app.apply.clicked()  # Only this fixed fixture. No more UI calls during the job.
                return True
            if job.progress and last != job.progress:
                last = job.progress
                print(round(monotonic() - start, 1), last["step"], last["phase"], last["action"],
                      last["app"], last["clips"], last["verified"], flush=True)
            if job.state in ("pending", "running"):
                if monotonic()-start > 510:
                    app.stop()
                    raise TimeoutError("test deadline")
                return True
            data = job.data or {}
            print(json.dumps(data, ensure_ascii=False), flush=True)
            assert job.state == "success" and data["model"] == HELIUM
            assert data["settings"] == {"model": "gemini-helium", "thought_level": "xhigh"}
            assert set(data["verified"]) == {"note", "pdf", "finder", "motion"}
            assert data["pdf_pages"] == 1 and data["video_clips"] >= 6
            assert data["transport"] == "video/mp4"
            assert data["motion_evidence"][0]["via"] == "video/mp4"
            assert all(v["mime"] == "video/mp4" and v["bytes"] > 0 for v in data["video"])
            assert {v["app"] for v in data["video"]} >= {"browser","editor","preview"}
            folder = Path.home() / ".local/share/skydive-agent/missions"
            text = (folder / data["artifacts"]["note"]).read_text()
            assert all(word in text for word in [*URLS, "Python", "Rust"])
            assert (folder / data["artifacts"]["pdf"]).read_bytes().startswith(b"%PDF-")
            assert app.reveal.get_visible()
            passed = True
        except Exception:
            traceback.print_exc()
        app.quit()
        return False

    GLib.timeout_add(250, tick)
    app.run([])
    return passed


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--live-helium" or sys.argv[2] not in ("1", "2") or not __debug__:
        raise SystemExit("Read docs/verification.md before selecting --live-helium 1 or --live-helium 2.")
    with TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"] = tmp
        selected = "gemini-helium-xhigh" + ("-2" if sys.argv[2] == "2" else "")
        raise SystemExit(0 if live_run(selected) else 1)
