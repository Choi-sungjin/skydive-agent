"""Map only a private copy of the desk. No live audio, models or desktop actions."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def scenario(app):
    assert app.entry.get_mapped() and app.context.get_mapped()
    fields = [item.translate_coordinates(app.window,0,0)[1] for item in (app.entry,app.context,app.model)]
    assert fields == sorted(fields) and fields[0] < fields[1] < fields[2]
    app.entry.set_text("ㅎㅏㄴㄱㅡㄹ\n시험")
    app.context.set_text("컨텍스트 123")
    app.entry.set_position(-1)
    app.up.clicked()
    yield
    assert app.entry.committed() == "시험\n한글"
    from skydive.ipc import request
    app.context.grab_focus()
    app.window.hide()
    yield
    assert not app.entry.get_mapped()
    assert request({"op":"show", "text":"ignore"}).get("ok") is False
    assert request({"op":"show"}) == {"ok":True}
    yield
    assert app.entry.get_mapped() and app.window.get_focus() == app.entry
    assert app.entry.committed() == "시험\n한글"
    app.new_live.clicked()
    yield
    app.dialog.goal.set_text("보존할 목표")
    app.dialog.hide()
    app.shortcut_event(app.shortcut, "summon")
    yield
    assert app.dialog.goal.get_mapped() and app.dialog.get_focus() == app.dialog.goal
    assert app.dialog.goal.committed() == "보존할 목표"
    from skydive.bridge import Gtk
    app.dialog.response(Gtk.ResponseType.CANCEL)
    app.floating = None
    app.float_button.clicked()
    yield
    app.floating.source.set_active_id("prompt")
    assert app.floating.text.get_buffer() == app.entry.get_buffer()
    initial = app.floating.get_position()
    app.floating.relocate()
    yield
    if app.floating.get_position() == initial:
        app.floating.relocate()
        yield
    assert app.floating.get_position() != initial
    app.floating.hide()
    original = app.window.get_size()[1]
    app.compact_button.clicked()
    yield
    assert app.compact and app.window.get_size()[1] < original
    cursor = app.entry.get_position()
    app.refresh_button.clicked()
    yield
    assert app.context.committed() == "컨텍스트 123"
    assert app.entry.committed() == "시험\n한글" and cursor == app.entry.get_position()
    start = app.window.get_position()
    app.place_button.clicked()
    yield
    if app.window.get_position() == start:
        app.place_button.clicked()
        yield
    assert app.window.get_position() != start
    assert not app.inbox.pending()
    # Real mapped widgets with a synthetic, in-memory engine. No permissions.
    from threading import Event
    done = Event()
    def idle_engine(command, agent, progress):
        done.wait(6)
        return dict(ok=True, app="workspace", action="live",planner=command.planner,summary="완료")
    app.engine.perform = idle_engine
    app.model.set_active_id("codex")
    app.new_live.clicked()
    yield
    assert app.dialog.handsfree.get_mapped() and not app.dialog.handsfree.get_active()
    app.dialog.sites.set_text("https://example.org/")
    app.dialog.read_only.set_active(True)
    app.dialog.response(Gtk.ResponseType.OK)
    app.apply.clicked()
    yield
    desk = app.live_desk
    assert desk.panel.get_mapped() and not app.scope.get_mapped()
    assert app.entry.get_sensitive() and app.mic.get_sensitive()
    desk.controller.preview((256,160,bytes([19,50,55])*(256*160)))
    yield
    assert desk.image.get_pixbuf().get_width() == 256
    app.entry.set_text("다음 화면을 확인해 줘")
    app.prepare.clicked()
    assert desk.controller.revision == 1
    desk.hold.clicked()
    assert desk.controller.paused
    desk.hold.clicked()
    assert not desk.controller.paused
    done.set()
    yield
    assert not desk.panel.get_mapped() and app.scope.get_mapped()
    print("PASS · live preview · interrupt · pause · resume · cleanup")
    print("PASS · prompt recall · dialog recall · input order · Korean · moving lines · pop-out · compact mode · refresh · moving window")


def main():
    with TemporaryDirectory(dir="/tmp") as tmp:
        os.environ["XDG_RUNTIME_DIR"] = tmp
        from skydive.bridge import Bridge, GLib, Gio
        app = Bridge()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.start_shortcut = lambda: None
        steps = scenario(app)
        passed = False

        def tick():
            nonlocal passed
            try:
                if app.refresh_button.get_sensitive():
                    next(steps)
                return True
            except StopIteration:
                passed = True
            except Exception:
                traceback.print_exc()
            app.quit()
            return False

        GLib.timeout_add(400, tick)
        GLib.timeout_add_seconds(15,app.quit)
        app.run([])
        assert passed


if __name__ == "__main__":
    main()
