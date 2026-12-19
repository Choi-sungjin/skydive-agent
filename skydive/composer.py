"""Multiline desktop editors with native macOS input and committed Hangul repair."""
import os
from pathlib import Path
import sys

import gi

from .hangul import CommittedText, compose

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, GObject, Gtk, Pango  # noqa: E402


def _initialize_quartz():
    # Framework Python can point GTK at Python.app/Contents/Resources instead
    # of the GTK installation. Without its cache, macOS falls back to simple
    # key events and never sees marked text. GTK reads this registry only once.
    if sys.platform != "darwin" or "GTK_IM_MODULE_FILE" in os.environ:
        return
    display = Gdk.Display.get_default()
    if not display or display.__gtype__.name != "GdkQuartzDisplay":
        return
    path = gi.Repository.get_default().get_typelib_path("Gtk")
    if not path:
        return
    modules = Path(path).parent.parent / "gtk-3.0/3.0.0"
    registry = modules / "immodules.cache"
    if registry.is_file() and (modules / "immodules/im-quartz.so").is_file():
        os.environ["GTK_IM_MODULE_FILE"] = str(registry)
        try:
            Gtk.IMMulticontext().get_preedit_string()
        finally:
            os.environ.pop("GTK_IM_MODULE_FILE", None)


_initialize_quartz()


class _InputMethod:
    """Prefer the system IME. Repair split commits only after marked text ends."""

    def _setup_ime(self):
        self._composition = CommittedText()
        self._marked = self._changing = False
        self._idle = None
        self.connect("preedit-changed", self._preedit)
        self.connect("changed", self._schedule)
        self.connect("destroy", self._cancel)
        self._schedule()

    def _cancel(self, *_):
        if self._idle is not None:
            GLib.source_remove(self._idle)
            self._idle = None

    def _preedit(self, _, marked):
        self._marked = bool(marked)
        if self._marked:
            self._cancel()
            self._composition.tail = None
        else:
            self._schedule()

    def _schedule(self, *_):
        # The insertion handler still owns the cursor during ::changed.
        if not self._changing and not self._marked and self._idle is None:
            self._idle = GLib.idle_add(self._repair, priority=GLib.PRIORITY_HIGH_IDLE)

    def _repair(self):
        self._idle = None
        if not self._marked:
            text = self.get_text()
            fixed, cursor, anchor = self._composition.edit(text, self.get_position(), self._anchor())
            if fixed != text:
                self._changing = True
                try:
                    self.get_buffer().set_text(fixed, -1)
                    self.select_region(anchor, cursor)
                finally:
                    self._changing = False
        return GLib.SOURCE_REMOVE

    def committed(self):
        if self._marked:
            return ""  # A Return key committed to the IME must not submit a partial command.
        if self._idle is not None:
            self._cancel()
            self._repair()
        return self.get_text()


class HangulEntry(Gtk.Entry, _InputMethod):
    """Single-line editor for compact dialog fields."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._setup_ime()

    def _anchor(self):
        return self.props.selection_bound


class _Buffer(Gtk.TextBuffer):
    """Cap insertions at the cursor, including native paste and IME commits."""

    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def do_insert_text(self, pos, new_text, _length):
        room = self.limit - self.get_char_count()
        if len(new_text) > room:
            new_text = compose(new_text)[:max(0, room)]
        if new_text:
            Gtk.TextBuffer.do_insert_text(self, pos, new_text, len(new_text.encode("utf-8")))


class Composer(Gtk.TextView, _InputMethod):
    """A multiline prompt or context editor, suitable for a Gtk.ScrolledWindow."""

    __gsignals__ = {
        "activate": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "changed": (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self, text="", placeholder_text="", max_length=1000, **kwargs):
        if type(max_length) is not int or max_length < 1:
            raise ValueError("invalid editor size")
        self._placeholder = placeholder_text
        buffer = _Buffer(max_length)
        super().__init__(buffer=buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                         left_margin=12, right_margin=12, top_margin=10, bottom_margin=10, **kwargs)
        self.get_style_context().add_class("composer")
        self._setup_ime()
        buffer.connect("changed", self._buffer_changed)
        self.connect("key-press-event", self._keypress)
        if text:
            self.set_text(text)

    def _buffer_changed(self, _):
        self.emit("changed")
        self.queue_draw()

    def set_placeholder_text(self, text):
        self._placeholder = text
        self.queue_draw()

    def get_placeholder_text(self):
        return self._placeholder

    def do_draw_layer(self, layer, cr):
        if (layer == Gtk.TextViewLayer.BELOW_TEXT and self._placeholder and not self._marked
                and not self.get_buffer().get_char_count()):
            layout = self.create_pango_layout(self._placeholder)
            width = self.get_allocated_width() - self.get_left_margin() - self.get_right_margin()
            layout.set_width(max(1, width) * Pango.SCALE)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            rect = self.get_iter_location(self.get_buffer().get_start_iter())
            cr.save()
            cr.push_group()
            Gtk.render_layout(self.get_style_context(), cr, rect.x, rect.y, layout)
            cr.pop_group_to_source()
            cr.paint_with_alpha(.55)
            cr.restore()

    def set_max_length(self, limit):
        if type(limit) is not int or limit < 1:
            raise ValueError("invalid editor size")
        self.get_buffer().limit = limit
        if len(self.get_text()) > limit:
            self.set_text(self.get_text()[:limit])

    def get_max_length(self):
        return self.get_buffer().limit

    def set_text(self, text):
        self._composition.tail = None
        self.get_buffer().set_text(compose(text))
        self.set_position(-1)

    def get_text(self):
        buffer = self.get_buffer()
        return buffer.get_text(*buffer.get_bounds(), True)

    def get_text_length(self):
        return self.get_buffer().get_char_count()

    def get_position(self):
        return self.get_buffer().props.cursor_position

    def _anchor(self):
        buffer = self.get_buffer()
        return buffer.get_iter_at_mark(buffer.get_selection_bound()).get_offset()

    def set_position(self, pos):
        buffer = self.get_buffer()
        buffer.place_cursor(buffer.get_iter_at_offset(pos))

    def select_region(self, anchor, cursor):
        buffer = self.get_buffer()
        buffer.select_range(buffer.get_iter_at_offset(cursor), buffer.get_iter_at_offset(anchor))

    def get_selection_bounds(self):
        return tuple(it.get_offset() for it in self.get_buffer().get_selection_bounds())

    def insert_text(self, text, position):
        buffer = self.get_buffer()
        at = buffer.get_iter_at_offset(position)
        buffer.insert(at, text)
        return at.get_offset()

    def _replace_selection(self, text):
        if self._marked or not self.get_editable():
            return False
        self.committed()
        buffer = self.get_buffer()
        start, end = sorted((self.get_position(), self._anchor()))
        if buffer.get_char_count() - (end - start) + len(text) > buffer.limit:
            return False
        buffer.begin_user_action()
        try:
            buffer.delete_selection(False, True)
            buffer.insert_at_cursor(text)
        finally:
            buffer.end_user_action()
        self.scroll_mark_onscreen(buffer.get_insert())
        return True

    def insert_voice(self, text):
        """Replace just the selection, or insert at the caret. Never truncate speech."""
        if not isinstance(text, str) or not text.strip() or "\x00" in text:
            return False
        return self._replace_selection(compose(text.replace("\r\n", "\n").replace("\r", "\n")))

    def move_lines(self, direction):
        """Move the current line or selected block, preserving selection direction."""
        if direction not in (-1, 1) or self._marked or not self.get_editable():
            return False
        text = self.committed()
        anchor, cursor = self._anchor(), self.get_position()
        lo, hi = sorted((anchor, cursor))
        # An endpoint at the start of the next line doesn't select that line.
        first = text.count("\n", 0, lo)
        last = text.count("\n", 0, hi - int(lo != hi))
        lines = text.split("\n")
        if direction < 0:
            if first == 0:
                return False
            neighbor = lines.pop(first - 1)
            lines.insert(last, neighbor)
        else:
            if last == len(lines) - 1:
                return False
            neighbor = lines.pop(last + 1)
            lines.insert(first, neighbor)
        shift = direction * (len(neighbor) + 1)
        self.set_text("\n".join(lines))
        self.select_region(min(len(text), anchor + shift), min(len(text), cursor + shift))
        self.scroll_mark_onscreen(self.get_buffer().get_insert())
        return True

    def move_selection(self, position):
        """Move a selection within this buffer even at the character limit."""
        if self._marked or not self.get_editable():
            return False
        text = self.committed()
        anchor, cursor = self._anchor(), self.get_position()
        lo, hi = sorted((anchor, cursor))
        if not 0 <= position <= len(text) or lo == hi or lo <= position <= hi:
            return False
        rest = text[:lo] + text[hi:]
        target = position - (hi - lo) if position > hi else position
        self.set_text(rest[:target] + text[lo:hi] + rest[target:])
        self.select_region(target + anchor - lo, target + cursor - lo)
        return True

    def do_drag_drop(self, context, x, y, timestamp):
        # Native drag starts, targeting and autoscroll remain with Gtk.TextView.
        # Avoid inserting a duplicate before deleting the source at max_length.
        if Gtk.drag_get_source_widget(context) == self and context.get_selected_action() == Gdk.DragAction.MOVE:
            coords = self.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, x, y)
            _, at, trailing = self.get_iter_at_position(*coords)
            moved = self.move_selection(at.get_offset() + trailing)
            Gtk.drag_finish(context, moved, False, timestamp)
            return True
        return Gtk.TextView.do_drag_drop(self, context, x, y, timestamp)

    def do_activate(self):
        if self._marked or not self.get_editable() or not self.committed().strip():
            self.stop_emission_by_name("activate")

    def _keypress(self, _, event):
        key = event.keyval
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            was_marked = self._marked
            if self.im_context_filter_keypress(event) or was_marked or self._marked:
                return True
            if event.state & Gdk.ModifierType.SHIFT_MASK:
                self._replace_selection("\n")
            else:
                self.emit("activate")
            return True
        if not self._marked and event.state & Gdk.ModifierType.MOD1_MASK and key in (Gdk.KEY_Up, Gdk.KEY_Down):
            self.move_lines(-1 if key == Gdk.KEY_Up else 1)
            return True
        return False
