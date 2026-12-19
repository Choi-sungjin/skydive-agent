"""Opt-in interactive smoke test. Opens Calculator and a private test browser."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def node(name):
    process = subprocess.check_output(["cargo", "run", "--quiet", "--locked", "-p", "skydive-agent",
                                       "--example", name], cwd=ROOT, timeout=40)
    return json.loads(process)


def scenario(app):
    from skydive.agent import call
    assert node("shared_status")["armed"]
    assert node("skydive_task_1")["request"]["state"] == "pending"
    app.refresh()
    assert app.current.agent == "atlas.skydive_task_1"
    app.apply.clicked()
    yield
    calc = node("results")["requests"][-1]["result"]
    assert calc["display"] == "165" and calc["pointer"]["agent"] == "Atlas 1"
    print("Calculator", calc["display"], calc["pointer"]["agent"], flush=True)
    app.entry.set_text("브라우저 열기")
    app.prepare.clicked()
    yield
    assert app.current.app == "browser"
    app.apply.clicked()
    yield
    opened = app.engine.views["browser"]
    for verb, agent, extra in (("type", "writer", dict(text="Skydive")), ("press", "tester", {})):
        req = call("skydive_control", dict(app="browser", action=verb, agent=agent, index=1,
                                          snapshot=opened["snapshot"], **extra))
        app.refresh()
        app.select.set_active_id(str(req["request"]["number"]))
        assert app.current.agent == agent and app.apply.get_sensitive()
        app.apply.clicked()
        yield
        row = call("skydive_result", dict(request_id=req["request_id"]))["request"]
        assert row["state"] == "success", row["state"]
        opened = row["result"]
    print("Browser", opened["title"], flush=True)
    assert "입력 확인 완료" in opened["title"]
    assert node("browser_inspect")["ok"]
    app.refresh()
    app.reject.clicked()
    assert node("results")["requests"][-1]["state"] == "rejected"
    assert node("calculator_open")["ok"]
    app.halt.clicked()
    assert not node("shared_status")["armed"]
    assert node("results")["requests"][-1]["state"] == "cancelled"
    app.halt.clicked()
    assert node("shared_status")["armed"]


def main():
    with TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"] = tmp
        from skydive.bridge import Bridge, GLib, Gio
        app = Bridge()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        steps = scenario(app)
        passed = False

        def tick():
            nonlocal passed
            try:
                if not app.running and not app.preparing:
                    next(steps)
                return True
            except StopIteration:
                passed = True
            except Exception:
                traceback.print_exc()
            app.quit()
            return False

        GLib.timeout_add(250, tick)
        GLib.timeout_add_seconds(100, app.quit)
        app.run([])
        assert passed


if __name__ == "__main__":
    main()
