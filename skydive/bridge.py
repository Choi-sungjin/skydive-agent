"""A local command bar, named agent queue and human approval surface."""
import json
import os
from pathlib import Path
from queue import Queue
import re
import subprocess
import sys
from threading import Event, Thread

import gi

from .agent import fields
from .commands import APPS, NAMES, parse, plan
from .drivers import AGENTS, ask
from .engine import Engine, ROOT
from .goals import LIMIT, PLANNERS, mission
from .hangul import CommittedText, compose
from .identity import badge
from .inbox import Inbox
from .ipc import Server
from .live_scope import PROFILES as HELIUM, live_goal
from .safety import Gate

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402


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


class HangulEntry(Gtk.Entry):
    """Prefer the system IME. Repair split commits only after marked text ends."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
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
            fixed, cursor, anchor = self._composition.edit(text, self.get_position(), self.props.selection_bound)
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


CSS = b"""
window, headerbar { background: #11181e; color: #eaf3f5; box-shadow: none; }
headerbar { border-bottom: 1px solid #31414c; }
label { color: #ecf5f5; text-shadow:none; }
.heading { font-size:20px; font-weight:bold; }
.muted { color:#adc0cb; }
.live { color:#92e5c4; font-weight:bold; }
.disclosure { color:#ffda93; font-weight:bold; }
button, entry, menu, menuitem, combobox cellview {
  background:#202e38; color:#edf6fa; border-color:#3d5260; text-shadow:none; box-shadow:none;
}
entry, button { border-radius:7px; padding:6px 12px; }
entry { background:#0c1319; font-size:15px; }
button label, button arrow, menu label { color:inherit; }
button:hover, menuitem:hover { background:#304858; }
button.main { background:#92e5c4; color:#0c2d2b; font-weight:bold; border-color:#92e5c4; }
button.main:hover { background:#b1f8dd; }
button.stop { background:#41252c; border-color:#874f58; color:#ffc2bf; }
button:disabled, button.main:disabled { background:#19242c; color:#8296a2; border-color:#334652; }
button:focus,entry:focus { border-color:#92e5c4; outline-color:#92e5c4; }
textview,textview text { background:#18232c; color:#f4fafc; }
scrolledwindow { border:1px solid #334652; border-radius:7px; }
checkbutton check { border:1px solid #72909e; border-radius:4px; background:#18232c; }
checkbutton check:checked { background:#92e5c4; color:#0c2d2b; }
progressbar trough { background:#283943; min-height:6px; border:0; }
progressbar progress { background:#92e5c4; min-height:6px; border:0; }
"""


def label(text, style=""):
    view = Gtk.Label(label=text, xalign=0)
    view.set_line_wrap(True)
    if style:
        view.get_style_context().add_class(style)
    return view


def button(title, handler, style=""):
    view = Gtk.Button(label=title)
    if style:
        view.get_style_context().add_class(style)
    view.connect("clicked", handler)
    return view


def row(*items):
    line = Gtk.Box(spacing=8)
    for view, expand in items:
        line.pack_start(view, expand, expand, 0)
    return line


def pane(height):
    view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(12)
    view.set_right_margin(12)
    view.set_top_margin(10)
    view.set_bottom_margin(10)
    scroll = Gtk.ScrolledWindow()
    scroll.set_min_content_height(height)
    scroll.add(view)
    return scroll, view.get_buffer()


PHASES = {"preparing": "기기 권한과 영상 모델 확인", "thinking": "다음 단계 계획", "acting": "실행 중", "watching": "창 영상 확인",
          "verified": "검증 완료", "retry": "다시 시도"}
TASKS = {"switch": "창 전환", "click": "클릭", "scroll": "스크롤", "mission": "문서 작업", "live": "Helium 라이브", "read": "공개 페이지 읽기", "workbench": "영상 실습 열기",
         "enter": "숫자 입력", "reset": "입력 지우기", "verify": "입력 검증", "observe": "창 영상 분석",
         "note": "텍스트 작성", "pdf": "PDF 생성", "reveal": "Finder에서 선택", "finish": "마무리",
         "invalid": "응답 확인", "blocked": "진행 불가"}
OUTPUTS = {"note": "텍스트", "pdf": "PDF", "finder": "Finder에서 선택", "motion": "영상 실습"}
VIDEO_NOTICE = ("목표와 작업 결과, 실제 창 화면이 담긴 MP4 영상이 Gemini Helium에 전송됩니다. "
                "개인정보와 비밀 정보를 가리고 시작하세요. 모델 사용량이 차감될 수 있습니다.")


def operation(app, action):
    return "  /  ".join(s for s in (APPS.get(app, "작업 공간" if app == "workspace" else app),
                                    NAMES.get(action, TASKS.get(action, action))) if s)


def summary(result):
    if result.get("action") in ("mission", "live") or result.get("app") == "workspace":
        planner = result.get("planner", "")
        steps = result.get("steps", [])
        lines = [f"{AGENTS.get(planner, planner)}  ·  {result.get('model') or '자율 작업'}",
                 f"{len(steps)}단계  ·  영상 {result.get('video_clips', 0)}개 분석"]
        if result.get("pdf_pages") and "pdf" in result.get("verified", ()):
            lines.append(f"PDF {result['pdf_pages']}쪽 · 본문 검사 완료")
        if not result.get("ok"):
            reason = result.get("error", "unknown")
            lines.append("완료하지 못했습니다  ·  " + {
                "accessibility_required": "Mac의 손쉬운 사용 권한을 확인하세요.",
                "screen_recording_permission_required": "Mac의 화면 기록 권한을 확인하세요.",
                "video_transport_unavailable": "현재 Helium 연결에서 MP4 전송을 지원하지 않습니다.",
                "ffmpeg_required": "FFmpeg를 설치한 뒤 다시 실행하세요.",
                "selected_window_changed": "선택한 창이 전환되었거나 닫혔습니다. 다시 선택해 주세요.",
                "protected_window": "보호된 창에서 영상 및 제어를 중지했습니다.",
                "live_timeout": "제한 시간이 지나 작업을 중지했습니다.",
                "video_setup_required": "README의 영상 모델 설치 절차를 확인하세요.",
                "model_not_confirmed": "선택한 모델과 추론 수준을 확인할 수 없습니다.",
                "model_unavailable": "계정에서 선택한 모델을 제공하지 않습니다.",
                "profile_missing": "선택한 Atlas 프로필에 먼저 로그인하세요.",
            }.get(reason, reason))
        if result.get("summary"):
            lines.append(result["summary"])
        lines.extend(result.get("artifacts", {}).values())
        for i, step in enumerate(steps, 1):
            mark = "✓" if step.get("ok") else "×"
            lines.append(f"{i:02}  {mark}  " + operation(step.get("app"), step.get("action"))
                         + ("  ·  " + step["error"] if step.get("error") else ""))
        return "\n".join(lines)
    if not result.get("ok"):
        return "실행 확인 실패 · " + result.get("error", "unknown")
    lines = [operation(result["app"], result["action"])]
    if result.get("readout"):
        lines.append("영상에서 읽은 값   " + "  →  ".join(row["value"] for row in result["readout"]))
    if result.get("description"):
        lines.append("로컬 영상 모델의 추정 · " + result["description"])
    if result.get("file"):
        lines.append(f"{result['file']}   ·   {result['characters']}자")
    if "display" in result:
        lines.append("계산기 표시값   " + result["display"])
    if result.get("title"):
        lines.append(result["title"])
    if result["action"] == "status":
        lines.append("실행 중" if result["running"] else "실행되지 않음")
    for item in result.get("elements", []):
        verbs = " · ".join(NAMES.get(a, a) for a in item["actions"])
        lines.append(f"{item['index']:02}   {item['label']}    {verbs}")
    return "\n".join(lines)


class ScopeDialog(Gtk.Dialog):
    """Collect a proposed scope. Only the main window can approve it."""

    def __init__(self, parent, planner, goal, title, options):
        super().__init__(title=title, transient_for=parent, modal=True,
                         destroy_with_parent=True)
        self.set_default_size(594, -1)
        self.set_keep_above(True)
        self.add_button("취소", Gtk.ResponseType.CANCEL)
        submit = self.add_button("검토 목록에 추가", Gtk.ResponseType.OK)
        submit.get_style_context().add_class("main")
        self.connect("key-press-event", self.cancel_on_escape)
        self.grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        self.grid.set_border_width(18)
        self.get_content_area().add(self.grid)
        self.grid.attach(label(title + "  ·  목표와 허용 범위", "heading"), 0, 0, 2, 1)
        self.planner = Gtk.ComboBoxText()
        for key in options:
            self.planner.append(key, AGENTS[key])
        self.planner.set_active_id(planner if planner in options else options[0])
        self.field("계획 모델", self.planner, 1)
        self.goal = HangulEntry(text=goal, placeholder_text="예시 페이지의 핵심 내용을 한국어로 정리해 줘")
        self.field("목표", self.goal, 2)
        self.notice = label("", "disclosure")
        self.notice.set_max_width_chars(54)
        self.grid.attach(self.notice, 0, 11, 2, 1)
        self.info = label("목록에 추가한 뒤 메인 창에서 범위를 승인하면 시작합니다.", "live")
        self.info.set_max_width_chars(54)
        self.grid.attach(self.info, 0, 12, 2, 1)

    def field(self, title, widget, line):
        self.grid.attach(label(title, "muted"), 0, line, 1, 1)
        widget.set_hexpand(True)
        self.grid.attach(widget, 1, line, 1, 1)

    def cancel_on_escape(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.response(Gtk.ResponseType.CANCEL)
            return True
        return False


class MissionDialog(ScopeDialog):
    def __init__(self, parent, planner, goal):
        super().__init__(parent, planner, goal, "문서 작업", PLANNERS)
        self.sources = []
        for index in range(3):
            url = Gtk.Entry(placeholder_text="https://example.com" if not index else "추가 주소 · 선택")
            url.get_accessible().set_name(f"공개 HTTPS 주소 {index + 1}")
            self.sources.append(url)
            self.field("공개 주소" if not index else "", url, 3 + index)
        self.required = HangulEntry(placeholder_text="쉼표로 구분해 최대 6개 · 선택")
        self.field("필수 문구", self.required, 6)
        self.outputs = {key: Gtk.CheckButton(label=OUTPUTS[key]) for key in ("note", "pdf", "finder")}
        for box in self.outputs.values():
            box.set_active(True)
        self.field("결과물", row(*[(box, False) for box in self.outputs.values()]), 7)
        self.motion = Gtk.CheckButton(label="전용 브라우저에서 A·B 숫자를 영상으로 읽고 입력")
        self.field("영상 실습", self.motion, 8)
        self.planner.connect("changed", self.disclosure)
        self.disclosure()

    def disclosure(self, *_):
        text = (VIDEO_NOTICE if self.planner.get_active_id() in HELIUM else
                "창 영상은 이 기기에서 처리합니다. 목표와 공개 페이지 내용, 영상 분석 결과, 생성 문서가 "
                "선택한 모델에 전달됩니다. 모델 사용량이 차감될 수 있습니다.")
        self.notice.set_text(f"승인 후 최대 {LIMIT}회 동작을 결정합니다. " + text)

    def proposal(self):
        if self.required._marked:
            raise ValueError("preedit")
        sources = [field.get_text().strip() for field in self.sources]
        words = [word.strip() for word in self.required.committed().split(",")]
        outputs = [key for key, box in self.outputs.items() if box.get_active()]
        return mission(dict(goal=self.goal.committed().strip(), planner=self.planner.get_active_id(),
                            sources=list(filter(None, sources)), outputs=outputs,
                            required=list(filter(None, words)), motion_test=self.motion.get_active()))


class LiveDialog(ScopeDialog):
    """The window picker is available only in this local, explicit review flow."""

    def __init__(self, parent, planner, goal):
        super().__init__(parent, planner, goal, "Helium 라이브", HELIUM)
        self.goal.set_placeholder_text("선택한 창을 확인하고 원하는 작업을 적어 주세요.")
        self.browser = Gtk.CheckButton(label="전용 브라우저 사용")
        self.browser.set_active(True)
        self.documents = Gtk.CheckButton(label="새 텍스트·PDF 작성 및 Finder에서 표시")
        self.field("허용 범위", row((self.browser, False), (self.documents, False)), 3)
        self.sites = Gtk.Entry(placeholder_text="https://example.com 등 최대 8개 · 쉼표로 구분")
        self.browser.connect("toggled", lambda b: self.sites.set_sensitive(b.get_active()))
        self.field("허용 사이트", self.sites, 4)
        self.window_checks = []
        self.load_windows = button("창 목록 불러오기", self.list_windows)
        self.count = label("선택 0 / 6  ·  창 제목은 읽지 않습니다.", "muted")
        self.field("기존 창", row((self.load_windows, False), (self.count, True)), 5)
        self.window_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.window_list.set_border_width(8)
        self.window_list.add(label("민감한 앱은 제외됩니다. 필요한 창만 선택하세요.", "muted"))
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(100)
        scroll.add(self.window_list)
        self.field("", scroll, 6)
        self.limit = Gtk.SpinButton.new_with_range(3, 32, 1)
        self.limit.set_numeric(True)
        self.limit.set_value(18)
        self.field("단계 제한", row((self.limit, False), (label("3~32단계  ·  다른 모델은 문서 작업에서 선택하세요.", "muted"), True)), 7)
        self.notice.set_text(VIDEO_NOTICE)
        self.closed = False
        self.connect("destroy", self.closed_dialog)

    def closed_dialog(self, *_):
        self.closed = True

    def list_windows(self, *_):
        self.load_windows.set_sensitive(False)
        self.set_response_sensitive(Gtk.ResponseType.OK, False)
        self.count.set_text("허용 가능한 창 확인 중…")

        def load():
            from .live_scope import local_windows
            try:
                choices = local_windows()
            except (OSError, ValueError, subprocess.SubprocessError):
                choices = []
            GLib.idle_add(self.show_windows, choices)

        Thread(target=load, daemon=True).start()

    def show_windows(self, choices):
        if self.closed:
            return GLib.SOURCE_REMOVE
        for child in self.window_list.get_children():
            child.destroy()
        self.window_checks.clear()
        for item in choices:
            box = Gtk.CheckButton(label=f"{item['name']}   ·   창 {item['window']}")
            box.connect("toggled", self.selection_changed)
            self.window_checks.append((box, item))
            show = Gtk.Button(label="창 확인")
            show.set_tooltip_text("영상 전송 없이 이 창을 앞으로 가져옵니다.")
            show.connect("clicked", self.locate_window, item)
            self.window_list.add(row((box, True), (show, False)))
        if not choices:
            self.window_list.add(label("선택 가능한 창이 없습니다. 앱을 열고 권한을 확인하세요.", "muted"))
        self.window_list.show_all()
        self.selection_changed()
        self.load_windows.set_label("목록 새로고침")
        self.load_windows.set_sensitive(True)
        self.set_response_sensitive(Gtk.ResponseType.OK, True)
        return GLib.SOURCE_REMOVE

    def locate_window(self, control, item):
        from .live_scope import native_action, window_info
        control.set_sensitive(False)
        def complete(reply):
            if not self.closed:
                control.set_sensitive(True)
                self.info.set_text("창을 앞으로 가져왔습니다. 영상을 보낼 창인지 확인하세요." if reply.get("ok")
                                   else "창을 확인하지 못했습니다. 목록을 새로고침하세요.")
            return GLib.SOURCE_REMOVE

        def locate():
            reply = native_action("focus", window_info(item), agent="Skydive")
            GLib.idle_add(complete, reply)

        Thread(target=locate, daemon=True).start()

    def selection_changed(self, *_):
        selected = sum(box.get_active() for box, _ in self.window_checks)
        self.count.set_text(f"선택 {selected} / 6  ·  새로고침하면 선택이 해제됩니다.")
        for box, _ in self.window_checks:
            box.set_sensitive(selected < 6 or box.get_active())

    def proposal(self):
        sites = [s.strip() for s in self.sites.get_text().split(",") if s.strip()]
        return live_goal(dict(goal=self.goal.committed().strip(), planner=self.planner.get_active_id(),
                              browser=self.browser.get_active(), sites=sites if self.browser.get_active() else [],
                              documents=self.documents.get_active(), limit=self.limit.get_value_as_int(),
                              windows=[item for box, item in self.window_checks if box.get_active()]))


class Bridge(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.github.choisungjin.skydive.agent")
        self.window = self.server = self.timer = self.running = self.current = None
        self.engine = Engine()
        self.gate = Gate()
        self.inbox = Inbox(self.gate, self.engine.apps)
        self.choices = {}
        self.jobs = Queue()
        self.worker = None
        self.preparing = False
        self.local_names = {}
        self.video_stop = None
        self.recorder = None
        self.folder = None
        self.dialog = None
        self.shortcut = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        key = Gio.SimpleAction.new("halt", None)
        key.connect("activate", lambda *_: self.stop() if self.server else None)
        self.add_action(key)
        self.set_accels_for_action("app.halt", ["Escape"])

    def do_activate(self):
        if self.window:
            self.window.present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="Skydive Agent")
        self.window.set_default_size(720, 660)
        self.window.set_keep_above(True)
        bar = Gtk.HeaderBar(title="Skydive Agent", show_close_button=True)
        self.window.set_titlebar(bar)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(16)
        self.window.add(body)

        def add(view, expand=False):
            body.pack_start(view, expand, expand, 0)

        self.headline = label("작업을 입력하세요", "heading")
        self.halt = button("중지  Esc", self.toggle, "stop")
        self.new_live = button("Helium 라이브", self.create_mission, "main")
        self.new_live.set_tooltip_text("선택한 창의 영상을 Helium에 보내 작업합니다.")
        self.new_mission = button("문서 작업", self.create_mission)
        self.new_mission.set_tooltip_text("목표와 모델, 참고할 공개 페이지, 결과물 형식을 선택합니다."
                                          if "workspace" in self.engine.apps else "Mac에서 네이티브 도구를 빌드하세요.")
        add(row((self.headline, True), (self.new_live, False), (self.new_mission, False), (self.halt, False)))
        self.speaker = label("", "live")
        self.model = Gtk.ComboBoxText()
        for key, name in AGENTS.items():
            self.model.append(key, name)
        self.model.set_active_id("local")
        self.model.connect("changed", self.model_changed)
        self.mic = button("음성 입력", self.listen)
        self.prepare = button("명령 확인", self.prepare_input)
        self.entry = HangulEntry()
        self.entry.set_placeholder_text("할 일을 입력하고 Helium 라이브 또는 문서 작업을 선택하세요.")
        self.entry.set_max_length(1000)
        self.entry.connect("activate", self.prepare_input)
        add(row((self.model, False), (self.speaker, True), (self.mic, False)))
        add(row((self.entry, True), (self.prepare, False)))
        self.privacy = label("", "muted")
        add(self.privacy)
        self.model_changed()
        self.video_app = Gtk.ComboBoxText()
        for app in self.engine.apps:
            if app in APPS and app not in ("browser", "workspace"):
                self.video_app.append(app, APPS[app])
        self.video_app.set_active(0)
        self.watch = button("영상 시작", self.toggle_video)
        self.video_label = label("창 영상 꺼짐  ·  기기 내 분석", "muted")
        if "calculator" in self.engine.apps:
            add(row((self.video_app, False), (self.watch, False), (self.video_label, True)))
        self.count = label("대기 0건")
        self.select = Gtk.ComboBoxText()
        self.selection_handler = self.select.connect("changed", self.changed)
        self.reject = button("거절", self.decline)
        add(row((self.count, False), (self.select, True), (self.reject, False)))
        self.scope, self.preview = pane(80)
        add(self.scope)
        self.audience = label("한 건씩 검토하고 실행하세요.", "muted")
        self.apply = button("확인하고 실행", self.approve, "main")
        add(row((self.audience, True), (self.apply, False)))
        self.feedback = label("실행 결과", "live")
        self.feedback.set_max_width_chars(55)
        self.reveal = button("결과 폴더 열기", self.open_folder)
        self.reveal.set_no_show_all(True)
        add(row((self.feedback, True), (self.reveal, False)))
        self.meter = Gtk.ProgressBar()
        self.meter.set_no_show_all(True)
        add(self.meter)
        frame, self.output = pane(95)
        add(frame, True)
        self.output.set_text("앱을 열고 ‘계산기 화면 읽기’처럼 요청하면 버튼 목록을 확인할 수 있어요.\n"
                             "표시된 번호로 ‘계산기 3번 누르기’처럼 요청할 수도 있어요.")
        self.window.show_all()
        try:
            self.server = Server(self.inbox.receive).start()
        except OSError:
            self.headline.set_text("다른 창 또는 런타임 권한을 확인하세요.")
            self.halt.set_sensitive(False)
            self.refresh()
            return
        self.start_shortcut()
        self.worker = Thread(target=self.run_jobs, name="Skydive owner", daemon=True)
        self.worker.start()
        self.gate.ready()
        self.timer = GLib.timeout_add(300, self.refresh)
        self.refresh()
        self.entry.grab_focus()

    def start_shortcut(self):
        # Register one specific hotkey without listening to other keyboard events.
        binary = ROOT / ".build/stop-hotkey"
        if not binary.is_file():
            return
        try:
            proc = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return
        self.shortcut = proc

        def read():
            for line in proc.stdout:
                GLib.idle_add(self.shortcut_event, proc, line.strip())
            GLib.idle_add(self.shortcut_event, proc, "unavailable")

        Thread(target=read, name="Skydive stop shortcut", daemon=True).start()

    def shortcut_event(self, proc, event):
        if self.shortcut is not proc:
            return False
        if event == "stop":
            self.stop()
        elif event == "ready":
            self.halt.set_tooltip_text("다른 앱에서도 Ctrl+Shift+F12로 작업 중지")
            self.window.get_titlebar().set_subtitle("전역 중지  Ctrl+Shift+F12")
        elif event == "unavailable":
            self.window.get_titlebar().set_subtitle("이 창에서 Esc로 중지")
            self.halt.set_tooltip_text("전역 단축키를 사용할 수 없습니다.")
        return False

    def close_shortcut(self):
        proc, self.shortcut = self.shortcut, None
        if proc:
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=2)
            proc.stdout.close()

    def create_mission(self, origin=None):
        if self.running or self.preparing or self.gate.snapshot() is None or self.dialog:
            return
        dialog_type = LiveDialog if origin is self.new_live else MissionDialog
        self.dialog = dialog_type(self.window, self.model.get_active_id(), self.entry.committed())
        self.dialog.connect("response", self.submit_mission)
        self.dialog.show_all()
        self.dialog.goal.grab_focus()

    def submit_mission(self, dialog, response):
        if response == Gtk.ResponseType.OK and self.gate.snapshot() is not None:
            if not dialog.goal.committed().strip():
                dialog.info.set_text("작업 목표를 입력하세요.")
                return
            if isinstance(dialog, MissionDialog) and not any(dialog.outputs[k].get_active() for k in ("note", "pdf")):
                dialog.info.set_text("텍스트 또는 PDF를 선택하세요.")
                return
            try:
                cmd = dialog.proposal()
                reply = self.inbox.handle(dict(op="submit", agent="local", command=cmd.wire()))
            except ValueError:
                dialog.info.set_text("목표와 선택한 창, 허용 사이트를 확인하세요. 공개 HTTPS 주소를 입력하세요. 로그인이나 결제 주소는 사용할 수 없습니다."
                                     if isinstance(dialog, LiveDialog) else
                                     "목표는 1,000자까지, 필수 문구는 각 80자까지입니다. 서로 다른 공개 HTTPS 주소를 확인하세요.")
                return
            if not reply.get("ok"):
                dialog.info.set_text("등록하지 못했습니다  ·  " + reply["error"])
                return
            number = reply["request"]["number"]
            self.local_names[number] = "사용자"
            self.entry.set_text("")
            self.refresh()
            self.select.set_active_id(str(number))
        dialog.destroy()
        self.dialog = None

    def open_folder(self, *_):
        if not self.folder:
            return
        root = Path.home() / ".local/share/skydive-agent/missions"
        path = root / self.folder
        try:
            if path.parent != root or not path.is_dir() or path.resolve() != path:
                raise OSError()
            subprocess.run(["/usr/bin/open", str(path)], check=True, timeout=5, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            self.feedback.set_text("결과 폴더를 열 수 없습니다. 파일 위치를 확인하세요.")

    def model_changed(self, *_):
        key = self.model.get_active_id()
        self.speaker.set_text("STT  ·  Mac 한국어     /     답변  ·  " + AGENTS[key])
        self.prepare.set_label("명령 확인" if key == "local" else "모델에 요청")
        self.privacy.set_text("로컬 명령어 사용 · 음성은 이 Mac에서만 텍스트로 변환합니다." if key == "local"
                              else "모델에 요청하면 입력 문장만 선택한 제공자에 전달됩니다. 사용량이 차감될 수 있습니다.")

    def toggle_video(self, *_):
        if self.video_stop:
            self.video_stop.set()
            self.video_stop = None
            self.watch.set_label("영상 시작")
            self.video_label.set_text("창 영상 꺼짐  ·  기기 내 분석")
            self.video_app.set_sensitive(True)
        elif self.gate.snapshot() is not None and not (self.running and self.running.app == "workspace"):
            self.video_stop = Event()
            self.video_app.set_sensitive(False)
            self.watch.set_label("영상 중지")
            self.video_label.set_text("영상 입력 중  ·  로컬 모델 준비")
            Thread(target=self.stream, args=(self.video_app.get_active_id(), self.video_stop), daemon=True).start()

    def stream(self, app, stop):
        from .video import observe
        end = observe(app, "", stop, lambda reply: GLib.idle_add(self.observation, stop, reply))
        GLib.idle_add(self.observation, stop, end)

    def observation(self, stop, result):
        if self.video_stop is stop:
            if result.get("ok"):
                self.video_label.set_text(f"영상 입력 중  ·  {result['fps']} fps  ·  {result['through_frame']} 프레임")
                self.feedback.set_text("SmolVLM2  ·  기기 내 영상 분석")
                self.output.set_text(summary(result))
            else:
                self.toggle_video()
                self.video_label.set_text("영상 중지  ·  " + result["error"])
        return False

    def listen(self, *_):
        if self.preparing or self.running or self.gate.snapshot() is None:
            return
        self.begin("Mac 음성 인식 · 한국어 듣는 중", "mic")

    def prepare_input(self, *_):
        if self.preparing or self.running or self.gate.snapshot() is None or not self.entry.committed().strip():
            return
        key = self.model.get_active_id()
        self.begin(AGENTS[key] + " · 응답 준비 중", key)

    def begin(self, title, key):
        text = self.entry.committed()
        self.preparing = True
        self.headline.set_text(title)
        self.refresh()
        Thread(target=self.interpret, args=(key, text, self.gate.snapshot()), daemon=True).start()

    def interpret(self, key, raw, epoch):
        try:
            if key == "mic":
                with subprocess.Popen([ROOT / ".build/dictate", "--listen"], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL) as proc:
                    self.recorder = proc
                    try:
                        if not self.gate.allows(epoch):
                            proc.terminate()
                        data = json.loads(proc.communicate(timeout=45)[0])
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        raise
                    finally:
                        self.recorder = None
                if not data["ok"]:
                    raise ValueError(data["error"])
                response = data["text"]
            elif key == "local":
                from .commands import ALIASES
                match = re.fullmatch(r"(.+?) (\d+)번 (누르기|입력 (.+))", raw)
                if match:
                    app = ALIASES[match[1].lower()]
                    data = dict(app=app, action="type" if match[4] else "press",
                                index=int(match[2]), snapshot=self.engine.views[app]["snapshot"])
                    if match[4]:
                        data["text"] = match[4]
                    response = plan(data)
                else:
                    response = parse(raw)
            else:
                response = ask(key, raw)
            GLib.idle_add(self.prepared, key, epoch, response, None)
        except Exception as exc:
            reason = str(exc) if key == "mic" and isinstance(exc, ValueError) else "명령 형식이나 모델 연결을 확인하세요."
            GLib.idle_add(self.prepared, key, epoch, None, reason)

    def prepared(self, key, epoch, response, reason):
        self.preparing = False
        if self.gate.allows(epoch):
            self.headline.set_text("작업을 입력하세요")
            if reason:
                self.feedback.set_text("확인 필요")
                self.output.set_text({
                    "speech_permission_required": "시스템 설정에서 음성 인식 권한을 확인하세요.",
                    "microphone_permission_required": "시스템 설정에서 마이크 권한을 확인하세요.",
                    "on_device_unavailable": "이 Mac의 한국어 기기 내 음성 인식을 사용할 수 없습니다.",
                    "no_speech": "인식한 음성이 없습니다. 다시 말해 주세요."
                }.get(reason, reason))
            elif key == "mic":
                self.entry.set_text(compose(response))
                self.entry.set_position(-1)
                self.feedback.set_text("Mac 음성 인식 완료 · 내용을 확인하세요.")
            elif isinstance(response, str):
                self.feedback.set_text(AGENTS[key] + " · 답변")
                self.output.set_text(response)
            else:
                reply = self.inbox.handle(dict(op="submit", command=fields(response), agent=key))
                if reply.get("ok"):
                    number = reply["request"]["number"]
                    self.local_names[number] = AGENTS[key]
                    self.entry.set_text("")
                    self.refresh()
                    self.select.set_active_id(str(number))
                else:
                    self.feedback.set_text(reply["error"])
        self.refresh()
        return False

    def agent(self, item):
        return self.local_names.get(item.number, item.agent)

    def refresh(self):
        items = {str(t.number): t for t in self.inbox.pending()}
        count = f"대기 {len(items)}건"
        if count != self.count.get_text():
            self.count.set_text(count)
        if items.keys() != self.choices.keys():
            active = self.select.get_active_id()
            self.select.handler_block(self.selection_handler)
            self.select.remove_all()
            for key, item in items.items():
                self.select.append(key, f"#{key}    {self.agent(item)}   ·   {operation(item.app, item.action)}")
            if active in items:
                self.select.set_active_id(active)
            elif items and not self.choices and not self.running:
                self.select.set_active(0)
            self.choices = items
            self.local_names = {n: name for n, name in self.local_names.items()
                                if str(n) in items or (self.running and n == self.running.number)}
            self.select.handler_unblock(self.selection_handler)
        available = not (self.running or self.preparing) and self.gate.snapshot() is not None
        self.select.set_sensitive(bool(items) and available)
        for widget in (self.prepare, self.entry, self.model):
            if widget.get_sensitive() != available:
                widget.set_sensitive(available)
        self.new_mission.set_sensitive(available and "workspace" in self.engine.apps)
        self.new_live.set_sensitive(available and "workspace" in self.engine.apps)
        watching_allowed = self.gate.snapshot() is not None and not (
            self.running and self.running.app == "workspace")
        self.watch.set_sensitive(watching_allowed)
        self.video_app.set_sensitive(watching_allowed and not self.video_stop)
        self.mic.set_sensitive(available and (ROOT / ".build/dictate").is_file())
        self.changed()
        return GLib.SOURCE_CONTINUE

    def changed(self, *_):
        item = self.running or self.choices.get(self.select.get_active_id())
        cmd = item.command if item else None
        element = self.engine.selected(cmd) if cmd and cmd.index and not self.running else None
        fresh = bool(cmd and (not cmd.index or element))
        if item is not self.current or not getattr(self, "rendered", False):
            self.rendered = True
            self.current = item
            scope = cmd and cmd.app == "workspace"
            video = scope and cmd.planner in HELIUM
            self.scope.set_min_content_height(164 if scope else 80)
            self.apply.set_label("영상 전송 승인하고 실행" if video else "범위 승인하고 실행" if scope else "확인하고 실행")
            style = self.audience.get_style_context()
            if video:
                style.add_class("disclosure")
            else:
                style.remove_class("disclosure")
            if not cmd:
                message = "목록에서 다음 요청을 선택하세요." if self.choices else "에이전트의 요청이 여기에 표시됩니다."
                audience = "한 건씩 검토하고 실행하세요."
            else:
                message = cmd.describe(element["label"] if element else "")
                if not fresh:
                    message += "\n화면을 다시 읽고 새 번호로 요청하세요."
                audience = ("Atlas 팀에 결과 공유" if item.atlas else
                            "이 창에서 요청" if item.number in self.local_names else "외부 에이전트에 결과 전달")
                if scope:
                    audience += f"  ·  {AGENTS[cmd.planner]}  ·  최대 {getattr(cmd, 'limit', LIMIT)}단계\n"
                    audience += ("실제 창 화면을 MP4 영상으로 모델에 전송합니다. 사용량이 차감될 수 있습니다."
                                 if video else "승인 후 자동으로 실행하며 모델 사용량이 차감될 수 있습니다.")
                else:
                    audience += "  ·  화면 정보가 포함될 수 있습니다."
            self.preview.set_text(message)
            self.preview.place_cursor(self.preview.get_start_iter())
            self.audience.set_text(audience)
        self.apply.set_sensitive(fresh and not self.running and not self.preparing)
        self.reject.set_sensitive(bool(item) and not self.running)

    def decline(self, *_):
        if self.current and not self.running:
            self.inbox.reject(self.current)
            self.refresh()
            self.feedback.set_text("요청을 거절했습니다.")

    def approve(self, *_):
        item = self.current
        if not item or self.running or self.preparing:
            return
        command = item.command
        if not command or not self.inbox.claim(item):
            self.refresh()
            return
        self.running = item
        self.reveal.hide()
        if command.app == "workspace":
            if self.video_stop:
                self.toggle_video()
            self.video_label.set_text("선택한 모델에 창 영상 전송 허용됨" if command.planner in HELIUM else "자율 작업에서 창 영상을 확인합니다.")
            self.headline.set_text(f"{AGENTS[command.planner]}  ·  {TASKS.get(command.action, '자율 작업')} 중")
            self.feedback.set_text(f"#{item.number}  {self.agent(item)} 요청  ·  실행 모델 {AGENTS[command.planner]}")
            self.meter.set_fraction(0)
            self.meter.show()
            self.output.set_text("승인한 범위를 확인하고 있습니다.")
            self.audience.set_text(f"요청  {self.agent(item)}  ·  실행  {AGENTS[command.planner]}\n중지하려면 Esc를 누르세요.")
        else:
            self.headline.set_text(f"{badge(self.agent(item))}  ·  {NAMES.get(item.action, item.action)} 진행 중")
        self.refresh()
        self.jobs.put((item, command, self.agent(item)))

    def progress(self, item, progress):
        self.inbox.update(item, progress)
        GLib.idle_add(self.show_progress, item, dict(progress))

    def show_progress(self, item, progress):
        if self.running is not item or not self.gate.allows(item.epoch):
            return False
        planner = progress.get("planner") or item.command.planner
        step, limit = progress.get("step", 0), progress.get("limit") or getattr(item.command, "limit", LIMIT)
        phase = PHASES.get(progress.get("phase"), "진행 중")
        self.headline.set_text(f"{AGENTS.get(planner, planner)}  ·  {phase}")
        self.feedback.set_text(f"#{item.number}  {self.agent(item)} 요청  ·  실행 모델 {AGENTS.get(planner, planner)}")
        self.meter.set_fraction(min(1, max(0, step / limit)))
        active = progress.get("app")
        if item.command.action == "live":
            names = {f"w{n}": window.name for n,window in enumerate(item.command.windows,1)}
            names.update(note="TextEdit", pdf="미리보기", browser="전용 브라우저")
            active = names.get(active, active)
            if progress.get("clips"):
                self.video_label.set_text(f"Helium · MP4 6 fps · {str(active or '창 전환')[:16]}")
        activity = operation(active, progress.get("action"))
        lines = [f"{step} / {limit}단계  ·  {activity or phase}"]
        if "frames" in progress or "clips" in progress:
            lines.append(f"영상 {progress.get('clips', 0)}개  ·  {progress.get('frames', 0)}프레임")
        if progress.get("verified"):
            lines.append("검증 완료  ·  " + ", ".join(OUTPUTS.get(k, k) for k in progress["verified"]))
        self.output.set_text("\n".join(lines))
        return False

    def run_jobs(self):
        try:
            while (job := self.jobs.get()) is not None:
                item, command, agent = job
                try:
                    if not self.gate.allows(item.epoch):
                        result = {"ok": False, "error": "cancelled"}
                    elif command.app == "workspace":
                        result = self.engine.perform(command, agent,
                                                     progress=lambda p, t=item: self.progress(t, p))
                    else:
                        result = self.engine.perform(command, agent)
                except Exception:
                    result = {"ok": False, "error": "adapter_failed"}
                GLib.idle_add(self.finish, item, result)
        finally:
            self.engine.close()

    def finish(self, item, result):
        self.running = None
        cmd = item.command
        self.inbox.complete(item, result)
        self.meter.hide()
        if item.app == "workspace":
            self.video_label.set_text("창 영상 꺼짐  ·  기기 내 분석")
        if self.gate.allows(item.epoch):
            self.headline.set_text("작업을 입력하세요")
            actor = self.agent(item)
            if cmd and cmd.app == "workspace":
                planner = result.get("planner") or cmd.planner
                actor = f"{actor} 요청  ·  실행 모델 {AGENTS.get(planner, planner)}"
                paths = [Path(p) for p in result.get("artifacts", {}).values()]
                if paths and all(len(p.parts) == 2 and not p.is_absolute()
                                 and p.parent == paths[0].parent and ".." not in p.parts for p in paths):
                    self.folder = paths[0].parent
                    self.reveal.show()
            self.feedback.set_text(f"#{item.number}  {actor}  ·  " + ("완료" if result["ok"] else "실패"))
            self.output.set_text(summary(result))
        self.refresh()
        return False

    def stop(self):
        if self.video_stop:
            self.toggle_video()
        self.gate.invalidate()
        if (proc := self.recorder):
            proc.terminate()
        self.inbox.invalidate()
        self.engine.stopped.set()
        self.meter.hide()
        self.rendered = False
        if self.running and self.running.app == "workspace":
            self.video_label.set_text("창 영상 중지 요청 중")
        self.halt.set_label("다시 시작")
        self.headline.set_text("중지됨")
        self.feedback.set_text("대기 요청을 취소했습니다. 이미 실행된 동작은 유지됩니다.")
        self.refresh()

    def toggle(self, *_):
        if self.gate.snapshot() is not None:
            self.stop()
        elif not self.running and not self.preparing:
            self.gate.ready()
            self.engine.stopped.clear()
            self.halt.set_label("중지  Esc")
            self.headline.set_text("작업을 입력하세요")
            self.feedback.set_text("새 요청을 받습니다.")
            self.refresh()

    def do_shutdown(self):
        self.close_shortcut()
        if self.video_stop:
            self.toggle_video()
        self.gate.invalidate()
        if (proc := self.recorder):
            proc.terminate()
        self.inbox.invalidate()
        self.engine.stopped.set()
        if self.timer:
            GLib.source_remove(self.timer)
        if self.server:
            self.server.close()
        if self.worker:
            self.jobs.put(None)
            self.worker.join(timeout=4)
        Gtk.Application.do_shutdown(self)


if __name__ == "__main__":
    raise SystemExit(Bridge().run([]))
