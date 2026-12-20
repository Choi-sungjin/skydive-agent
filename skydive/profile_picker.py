"""GTK selector for complete, supported agent, model and account combinations."""
import gi

from .profiles import choices

gi.require_version("Gtk", "3.0")
from gi.repository import GObject, Gtk  # noqa: E402


class ProfilePicker(Gtk.Box):
    """Expose one existing planner ID and a single change event to the desk."""

    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_LAST, None, ())}

    def __init__(self, keys, initial):
        super().__init__(spacing=8)
        self.get_style_context().add_class("profile-picker")
        self._rows = {row["id"]: row for row in choices(keys)}
        self._active = None
        self._last = {}
        self._updating = False
        self.agent = self._column("에이전트")
        self.model = self._column("모델", expand=True)
        self.account = self._column("계정")
        self.set_active_id(initial if initial in self._rows else next(iter(self._rows)))

    def _column(self, title, *, expand=False):
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        caption = Gtk.Label(label=title, xalign=0)
        caption.get_style_context().add_class("small")
        combo = Gtk.ComboBoxText()
        combo.get_accessible().set_name(title)
        caption.set_mnemonic_widget(combo)
        combo.connect("changed", self._picked)
        column.pack_start(caption, False, False, 0)
        column.pack_start(combo, False, False, 0)
        self.pack_start(column, expand, True, 0)
        return combo

    @staticmethod
    def _populate(combo, rows, field, selected):
        options = list(dict.fromkeys(row[field] for row in rows))
        if options != [row[0] for row in combo.get_model()]:
            combo.remove_all()
            for option in options:
                combo.append(option, option)
        combo.set_active_id(selected[field])
        combo.set_sensitive(len(options) > 1)
        combo.set_tooltip_text(selected[field])

    def get_active_id(self):
        return self._active

    def set_active_id(self, key):
        if key not in self._rows:
            return False
        selected = self._rows[key]
        agent = selected["agent"]
        models = [row for row in self._rows.values() if row["agent"] == agent]
        accounts = [row for row in models if row["model"] == selected["model"]]
        # Repopulating a combo emits transient child changes. Disclosures and
        # automatic grants must only observe the resolved final combination.
        self._updating = True
        try:
            self._populate(self.agent, self._rows.values(), "agent", selected)
            self._populate(self.model, models, "model", selected)
            self._populate(self.account, accounts, "account", selected)
        finally:
            self._updating = False
        self._last[agent] = key
        if self._active != key:
            self._active = key
            self.emit("changed")
        return True

    def _picked(self, combo):
        if self._updating:
            return
        if combo.get_active_id() is None:
            self.set_active_id(self._active)
            return
        agent = self.agent.get_active_id()
        if combo is self.agent and agent in self._last:
            self.set_active_id(self._last[agent])
            return
        candidates = [row for row in self._rows.values() if row["agent"] == agent]
        if combo is not self.agent:
            model = self.model.get_active_id()
            candidates = [row for row in candidates if row["model"] == model]
            # An account follows a model switch only when that route exists.
            account = self.account.get_active_id()
            candidates = [row for row in candidates if row["account"] == account] or candidates
        self.set_active_id(candidates[0]["id"])
