"""An automatic-mode observation grant for exactly one currently focused window."""

import re
from time import monotonic

from . import automatic
from .native_apps import NativeOperator, named


class PinnedView:
    """A source-only adapter. There is no method to navigate, focus or operate a window."""

    def __init__(self, window, pool, current, goal):
        self.key = current or "foreground"
        self.pool = pool if current else None
        self.target = self.pool.bindings.get(current) if current else window
        if self.target is None:
            raise ValueError("missing_window")
        if window and window != self.target:
            raise ValueError("foreground_changed")
        # A browser-specific request must not send an unrelated foreground app.
        if "browser" in named(goal) and not re.search(
            r"safari|chrome|chromium|brave|firefox|microsoft\.edgemac|vivaldi|opera|company\.thebrowser",
            self.target.bundle, re.I,
        ):
            raise ValueError("missing_window")

    def window(self, key):
        if key != self.key:
            raise ValueError("selected_window_changed")
        if self.pool is None:
            # This invokes the local signature, privacy and focused-window check.
            if automatic.current_window() != self.target:
                raise ValueError("selected_window_changed")
        elif self.pool.current() != key or self.pool.bindings.get(key) != self.target:
            raise ValueError("selected_window_changed")
        return self.target

    def attach(self, feeds):
        params = dict(window=self.window(self.key), foreground=True)
        if self.key in ("gazebo", "mujoco"):
            params["child_root"] = self.pool.apps[self.key].root_pid
        feeds.attach(self.key, **params)


class _WhileVisible:
    """Cancel the current provider request as soon as the guarded stream ends."""

    def __init__(self, token, stream):
        self.token, self.stream = token, stream
        if hasattr(token, "generation"):
            self.generation, self.revision = token.generation, token.revision

    def is_set(self):
        return self.token.is_set() or self.stream.done.is_set()

    def wait(self, timeout=None):
        end = monotonic() + timeout if timeout is not None else None
        while not self.is_set():
            remaining = 0.04 if end is None else min(0.04, end - monotonic())
            if remaining <= 0:
                break
            self.stream.done.wait(remaining)
        return self.is_set()


class ForegroundObserver(NativeOperator):
    """Use the existing visual transports while locking the grant across all revisions."""

    def __init__(self, view, run):
        super().__init__(view, run)
        self.read_only = True

    def sync(self, run):
        if not self.scope:
            run.before_effect()
            self.apps.attach(self.feeds)
            self.scope = (self.apps.key,)
            self.start_feeds(run)

    def dispatch_guard(self, token):
        self.apps.window(self.apps.key)
        if self.feeds.sources[self.apps.key].done.is_set():
            raise ValueError("selected_window_changed")
        if token.is_set():
            raise ValueError("interrupted")

    def _ask(self, run, prompt, clip, meta, token, schema):
        source = self.feeds.sources[self.apps.key]
        try:
            answer = super()._ask(run, prompt, clip, meta, _WhileVisible(token, source), schema)
        except (RuntimeError, ValueError, OSError):
            if source.done.is_set() and not run.stopped.is_set():
                raise ValueError("selected_window_changed") from None
            raise
        # Do not surface an answer after the foreground or its eligibility changed.
        self.dispatch_guard(token)
        return answer
