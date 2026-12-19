"""Single-owner desktop engine. All commands are validated again before dispatch."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event

from .agent import fields
from .commands import APPS, Plan, plan
from .identity import badge, color
from .drivers import DIRECT

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / ".build/skydive-host"
BUTTONS = {
    "C": ("모두 지우기", "all clear", "ac", "clear", "지우기", "c"),
    "+": ("더하기", "add", "plus", "+"), "-": ("빼기", "subtract", "minus", "−", "-"),
    "*": ("곱하기", "multiply", "times", "×"), "/": ("나누기", "divide", "÷"),
    "=": ("등호", "equals", "equal", "="),
}


def error(name):
    return {"ok": False, "error": name}


def mission_preflight(*, direct=False, require_ax=True):
    """Check local dependencies before contacting a potentially metered planner."""
    from .video import availability, load_model
    if any(not (ROOT / ".build" / tool).is_file() for tool in
           ("skydive-host", "window-stream", "video-text", "artifact-host")):
        return "build_native_first"
    if require_ax and not native(Plan("editor", "status")).get("accessibility"):
        return "accessibility_required"
    if direct:
        from .direct import ready
        return ready()
    if not availability().get("permission"):
        return "screen_recording_permission_required"
    try:
        load_model()
    except (ImportError, OSError, RuntimeError, ValueError):
        return "video_setup_required"
    return None


def native(cmd, agent="Skydive", pointer=None):
    if not HOST.is_file():
        return error("build_native_first")
    try:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "SKYDIVE_AGENT_NAME": badge(agent),
               "SKYDIVE_AGENT_COLOR": color(agent)}
        if pointer:
            env.update(SKYDIVE_POINTER_X=str(pointer["x"]), SKYDIVE_POINTER_Y=str(pointer["y"]))
        run = subprocess.run([str(HOST)], env=env, input=json.dumps(fields(cmd)).encode(),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12)
        data = json.loads(run.stdout)
        if (not run.returncode and data.get("app") == cmd.app
                and data.get("action") == cmd.action and type(data.get("ok")) is bool):
            return data
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        pass
    return error("native_unavailable")


class Engine:
    def __init__(self):
        self.stopped = Event()
        self.steering = None
        self.browser = None
        self.views = {}
        self.pointer = None
        self.agent = "Skydive"
        self.apps = [*APPS, "workspace"] if sys.platform == "darwin" and HOST.is_file() else ["browser"]

    def selected(self, cmd):
        view = self.views.get(cmd.app)
        if not view or view.get("snapshot") != cmd.snapshot:
            return None
        return next((row for row in view["elements"]
                     if row["index"] == cmd.index and cmd.action in row["actions"]), None)

    def _native(self, cmd):
        if self.stopped.is_set():
            return error("cancelled")
        reply = native(cmd, self.agent, self.pointer)
        self.pointer = reply.get("pointer")
        return reply

    def perform(self, cmd, agent="Skydive", progress=None, *, automatic=None):
        self.agent = agent
        cmd = plan(fields(cmd))
        if automatic is not None:
            from .automatic import DesktopSession
            if not isinstance(automatic,DesktopSession) or cmd.action!="live":
                return error("invalid_auto_grant")
            automatic.check(cmd)
        if self.stopped.is_set():
            return error("cancelled")
        if cmd.app == "workspace":
            from .mission import Run
            progress = progress or (lambda _: None)
            progress(dict(step=0, phase="preparing", app="workspace", action=cmd.action,
                          planner=cmd.planner, clips=0, frames=0, verified=[]))
            if cmd.frames:
                from .frame_media import ready
                failure = ready(cmd.planner)
                if not failure and (cmd.action == "mission" or cmd.windows or cmd.documents):
                    if not native(Plan("editor","status")).get("accessibility"):
                        failure = "accessibility_required"
            elif cmd.action == "live" and cmd.planner not in DIRECT:
                failure = None
                if (cmd.windows or cmd.documents) and not native(Plan("editor","status")).get("accessibility"):
                    failure = "accessibility_required"
            else:
                failure = mission_preflight(direct=cmd.planner in DIRECT,
                                            require_ax=cmd.action != "live" or bool(cmd.windows) or cmd.documents)
            if failure:
                return dict(ok=False, error=failure, app=cmd.app, action=cmd.action, planner=cmd.planner)
            if cmd.action == "live":
                from .live import LiveRun
                if automatic is not None:
                    return LiveRun(cmd,self,progress,automatic=automatic).run()
                return LiveRun(cmd, self, progress).run()
            return Run(cmd, self, progress).run()
        if cmd.index and not self.selected(cmd):
            return error("stale_snapshot")
        if cmd.action == "video":
            from .video import observe
            return observe(cmd.app, cmd.text, self.stopped)
        if cmd.app == "browser":
            from .browser import Browser
            if self.browser is None:
                self.browser = Browser()
            reply = self.browser.perform(cmd.action, text=cmd.text, index=cmd.index or None,
                                         snapshot=cmd.snapshot, agent=agent.replace(" ", "-"))
        elif cmd.action == "calculate":
            reply = self.calculate(cmd.text)
        elif cmd.action == "new":
            reply = self.document(cmd.text)
        else:
            reply = self._native(cmd)
        self.views.pop(cmd.app, None)
        if self.stopped.is_set():
            return error("cancelled")
        if reply.get("ok") and reply.get("snapshot"):
            self.views[cmd.app] = reply
        return reply

    def calculate(self, expr, *, expected_window=None):
        if expected_window is None:
            opened = self._native(Plan("calculator", "open"))
            if not opened.get("ok"):
                return opened
        else:
            from .automatic import current_window
            if expected_window.bundle!="com.apple.calculator" or current_window()!=expected_window:
                return error("foreground_changed")
        view = self._native(Plan("calculator", "inspect"))
        for symbol in "C" + expr + "=":
            if expected_window is not None and current_window()!=expected_window:
                return error("foreground_changed")
            if self.stopped.is_set():
                return error("cancelled")
            if not view.get("ok"):
                return view
            choices = [e for e in view.get("elements", []) if "press" in e["actions"]
                       and e["label"].lower() in BUTTONS.get(symbol, (symbol,))]
            if len(choices) != 1:
                return error("calculator_button_unavailable")
            view = self._native(Plan("calculator", "press", index=choices[0]["index"], snapshot=view["snapshot"]))
        if not view.get("ok"):
            return view
        displays = [r["label"] for r in view.get("elements", []) if r["role"] == "AXStaticText"]
        if not displays:
            return error("display_unavailable")
        return dict(view, action="calculate", display=displays[-1])

    def document(self, text):
        # Always create a fresh private file. No user-selected paths or edits to open documents.
        root = Path.home() / ".local/share/skydive-agent/notes"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            return error("unsafe_notes_directory")
        with tempfile.NamedTemporaryFile(dir=root, prefix="Skydive-", suffix=".txt",
                                         mode="w", encoding="utf-8", delete=False) as handle:
            handle.write(text)
            path = Path(handle.name)
        if self.stopped.is_set():
            return error("cancelled")
        run = subprocess.run(["/usr/bin/open", "-a", "/System/Applications/TextEdit.app", str(path)],
                             stderr=subprocess.DEVNULL, timeout=8)
        if run.returncode or path.read_text(encoding="utf-8") != text:
            return error("document_open_failed")
        check = self._native(Plan("editor", "focus"))
        if not check.get("ok"):
            return error("document_focus_failed")
        return dict(ok=True, app="editor", action="new", file=path.name, characters=len(text),
                    pointer=check.get("pointer"))

    def close(self):
        self.stopped.set()
        if self.browser is not None:
            self.browser.close()
        self.views.clear()
