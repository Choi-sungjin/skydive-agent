"""Opt-in direct-video test. The seed and expected result are hidden from Helium."""
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOAL = ("선택한 계산기 창에서 현재 표시값에 5를 더해 등호를 누르세요. "
        "전용 브라우저 로컬 연습 페이지에 그 결과 숫자만 입력하고 확인 버튼을 눌러 주세요. "
        "완료 여부와 계산 결과를 한국어로 알려 주세요. 다른 앱은 사용하지 마세요.")


def run(profile):
    from skydive.bridge import Bridge, GLib, Gtk, Gio
    from skydive.commands import Plan
    from skydive.engine import Engine, native
    from skydive.live_browser import LiveBrowser
    from skydive.live_scope import local_windows
    from skydive.acp import HELIUM
    x = secrets.randbelow(80) + 10
    seed = Engine()
    result = seed.perform(Plan("calculator", "calculate", f"{x}+1"), "Test")
    seed.close()
    assert result.get("display") == str(x+1), result.get("error")
    windows = [w for w in local_windows() if w["bundle"] == "com.apple.calculator"]
    assert len(windows) == 1
    app = Bridge()
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    started = time.monotonic()
    shown = False
    ticket = None
    passed = False
    last = None
    checks = []
    original = LiveBrowser.perform

    def verify(browser, *args, **kwargs):
        reply = original(browser, *args, **kwargs)
        if reply.get("ok") and reply.get("title") == "Skydive · 입력 확인 완료":
            # Independent observation only after the local UI has confirmed the operation.
            checks.append(browser._page.locator("#note").input_value() == str(x+6))
        return reply

    def tick():
        nonlocal shown, ticket, last, passed
        try:
            elapsed = round(time.monotonic() - started, 1)
            if elapsed > 680:
                app.stop()
                raise TimeoutError("test_deadline")
            if not shown:
                app.new_live.clicked()
                d = app.dialog
                d.planner.set_active_id(profile)
                d.goal.set_text(GOAL)
                d.documents.set_active(False)
                d.browser.set_active(True)
                d.practice.set_active(True)
                d.limit.set_value(15)
                d.load_windows.clicked()
                shown = True
                return True
            if ticket is None:
                d = app.dialog
                if not d.window_checks and elapsed < 12:
                    return True
                box, = [box for box,w in d.window_checks if w == windows[0]]
                box.set_active(True)
                d.response(Gtk.ResponseType.OK)
                ticket = app.current
                scope = ticket.command
                if not (scope.goal == GOAL and scope.planner == profile and not scope.sites and scope.browser
                        and not scope.documents and len(scope.windows)==1
                        and scope.windows[0].window == windows[0]["window"] and app.apply.get_sensitive()):
                    raise RuntimeError("unexpected_scope")
                app.apply.clicked()
                return True
            if ticket.progress and ticket.progress != last:
                last = dict(ticket.progress)
                print(elapsed, last["step"], last["app"], last["action"], last["phase"], last["clips"], flush=True)
            if ticket.state in ("pending","running"):
                return True
            data = ticket.data or {}
            print(json.dumps(data,ensure_ascii=False), flush=True)
            assert ticket.state == "success" and data["model"] == HELIUM
            assert data["settings"] == {"model":"gemini-helium", "thought_level":"xhigh"}
            assert {"browser","w1"} <= {v["app"] for v in data["video"]}
            inspected = native(Plan("calculator","inspect"), "Test")
            values = [row["label"] for row in inspected["elements"] if row["role"]=="AXStaticText"]
            assert str(x+6) in values and any(checks), "display and browser must both match"
            print("independent check",x+1,"+ 5 =",x+6, "and local browser confirmed", flush=True)
            passed = True
        except Exception:
            traceback.print_exc()
        app.quit()
        return False

    GLib.timeout_add(250,tick)
    with patch.object(LiveBrowser, "perform", verify):
        app.run([])
    return passed


if __name__ == "__main__":
    if sys.argv[1:] not in (["--live","1"],["--live","2"]) or not __debug__:
        raise SystemExit("Read the live video permissions before using --live 1 or --live 2.")
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        os.environ["XDG_RUNTIME_DIR"] = temp
        raise SystemExit(0 if run("gemini-helium-xhigh"+("-2" if sys.argv[2] == "2" else "")) else 1)
