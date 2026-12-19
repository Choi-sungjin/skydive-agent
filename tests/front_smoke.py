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
    print("PASS · input order · Korean · moving lines · pop-out · compact mode · refresh · moving window")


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
