"""A local command bar, named agent queue and human approval surface."""
import json
from pathlib import Path
from queue import Queue
import re
import subprocess
from threading import Event, Thread

import gi

from .agent import fields
from .commands import APPS, NAMES, parse, plan
from .drivers import AGENTS, ask
from .engine import Engine, ROOT
from .goals import LIMIT, PLANNERS, Mission, mission
from .identity import badge
from .inbox import Inbox
from .ipc import Server
from .safety import Gate

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

CSS = b"""
window, headerbar { background: #11181e; color: #eaf3f5; box-shadow: none; }
headerbar { border-bottom: 1px solid #31414c; }
label { color: #ecf5f5; text-shadow:none; }
.heading { font-size:20px; font-weight:bold; }
.muted { color:#adc0cb; }
.live { color:#92e5c4; font-weight:bold; }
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
TASKS = {"mission": "자율 작업", "read": "공개 페이지 읽기", "workbench": "영상 실습 열기",
         "enter": "숫자 입력", "reset": "입력 지우기", "verify": "입력 검증", "observe": "창 영상 분석",
         "note": "텍스트 작성", "pdf": "PDF 생성", "reveal": "Finder에서 선택", "finish": "마무리",
         "invalid": "응답 확인", "blocked": "진행 불가"}
OUTPUTS = {"note": "텍스트", "pdf": "PDF", "finder": "Finder에서 선택", "motion": "영상 실습"}


def operation(app, action):
    return "  /  ".join(s for s in (APPS.get(app, "작업 공간" if app == "workspace" else app),
                                    NAMES.get(action, TASKS.get(action, action))) if s)


def summary(result):
    if result.get("action") == "mission" or result.get("app") == "workspace":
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


class MissionDialog(Gtk.Dialog):
    """Collect a proposed scope. Only the main window can approve it."""

    def __init__(self, parent, planner, goal):
        super().__init__(title="새 자율 작업", transient_for=parent, modal=True,
                         destroy_with_parent=True)
        self.set_default_size(594, -1)
        self.set_keep_above(True)
        self.add_button("취소", Gtk.ResponseType.CANCEL)
        submit = self.add_button("검토 목록에 추가", Gtk.ResponseType.OK)
        submit.get_style_context().add_class("main")
        self.connect("key-press-event", self.cancel_on_escape)
        grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        grid.set_border_width(20)
        self.get_content_area().add(grid)

        def field(title, widget, line):
            grid.attach(label(title, "muted"), 0, line, 1, 1)
            widget.set_hexpand(True)
            grid.attach(widget, 1, line, 1, 1)

        grid.attach(label("목표와 허용 범위", "heading"), 0, 0, 2, 1)
        self.planner = Gtk.ComboBoxText()
        for key in PLANNERS:
            self.planner.append(key, AGENTS[key])
        self.planner.set_active_id(planner if planner in PLANNERS else PLANNERS[0])
        field("계획 모델", self.planner, 1)
        self.goal = Gtk.Entry(text=goal, placeholder_text="예시 페이지의 핵심 내용을 한국어로 정리해 줘")
        field("목표", self.goal, 2)
        self.sources = []
        for index in range(3):
            url = Gtk.Entry(placeholder_text="https://example.com" if not index else "추가 주소 · 선택")
            url.get_accessible().set_name(f"공개 HTTPS 주소 {index + 1}")
            self.sources.append(url)
            field("공개 주소" if not index else "", url, 3 + index)
        self.required = Gtk.Entry(placeholder_text="쉼표로 구분해 최대 6개 · 선택")
        field("필수 문구", self.required, 6)
        self.outputs = {key: Gtk.CheckButton(label=OUTPUTS[key]) for key in ("note", "pdf", "finder")}
        for box in self.outputs.values():
            box.set_active(True)
        field("결과물", row(*[(box, False) for box in self.outputs.values()]), 7)
        self.motion = Gtk.CheckButton(label="전용 브라우저에서 A·B 숫자를 영상으로 읽고 입력")
        field("영상 실습", self.motion, 8)
        notice = label(f"승인한 범위에서 모델이 최대 {LIMIT}회 다음 동작을 결정합니다. 창 영상은 이 기기에서 "
                       "처리합니다. 목표와 공개 페이지 내용, 영상 분석 결과, 생성 문서가 선택한 모델에 "
                       "전달되며 사용량이 차감될 수 있습니다. 비밀 정보는 입력하지 마세요.", "muted")
        notice.set_max_width_chars(54)
        grid.attach(notice, 0, 9, 2, 1)
        self.info = label("목록에 추가한 뒤 메인 창에서 범위를 승인하면 시작합니다.", "live")
        self.info.set_max_width_chars(54)
        grid.attach(self.info, 0, 10, 2, 1)

    def cancel_on_escape(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.response(Gtk.ResponseType.CANCEL)
            return True
        return False

    def proposal(self):
        sources = [field.get_text().strip() for field in self.sources]
        words = [word.strip() for word in self.required.get_text().split(",")]
        outputs = [key for key, box in self.outputs.items() if box.get_active()]
        return mission(dict(goal=self.goal.get_text().strip(), planner=self.planner.get_active_id(),
                            sources=list(filter(None, sources)), outputs=outputs,
                            required=list(filter(None, words)), motion_test=self.motion.get_active()))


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
        self.new_mission = button("새 자율 작업", self.create_mission, "main")
        self.new_mission.set_tooltip_text("목표와 모델, 참고할 공개 페이지, 결과물 형식을 선택합니다."
                                          if "workspace" in self.engine.apps else "Mac에서 네이티브 도구를 빌드하세요.")
        add(row((self.headline, True), (self.new_mission, False), (self.halt, False)))
        self.speaker = label("", "live")
        self.model = Gtk.ComboBoxText()
        for key, name in AGENTS.items():
            self.model.append(key, name)
        self.model.set_active_id("local")
        self.model.connect("changed", self.model_changed)
        self.mic = button("음성 입력", self.listen)
        self.prepare = button("명령 확인", self.prepare_input)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("계산기에서 128+37 계산")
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
            self.server = Server(self.inbox.handle).start()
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

    def create_mission(self, *_):
        if self.running or self.preparing or self.gate.snapshot() is None or self.dialog:
            return
        self.dialog = MissionDialog(self.window, self.model.get_active_id(), self.entry.get_text())
        self.dialog.connect("response", self.submit_mission)
        self.dialog.show_all()
        self.dialog.goal.grab_focus()

    def submit_mission(self, dialog, response):
        if response == Gtk.ResponseType.OK and self.gate.snapshot() is not None:
            if not dialog.goal.get_text().strip():
                dialog.info.set_text("작업 목표를 입력하세요.")
                return
            if not any(dialog.outputs[k].get_active() for k in ("note", "pdf")):
                dialog.info.set_text("텍스트 또는 PDF를 선택하세요.")
                return
            try:
                cmd = dialog.proposal()
                reply = self.inbox.handle(dict(op="submit", agent="local", command=cmd.wire()))
            except ValueError:
                dialog.info.set_text("목표는 1,000자까지, 필수 문구는 각 80자까지입니다. 서로 다른 공개 HTTPS 주소를 확인하세요.")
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
        elif self.gate.snapshot() is not None and not (self.running and self.running.action == "mission"):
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
        if self.preparing or self.running or self.gate.snapshot() is None or not self.entry.get_text().strip():
            return
        key = self.model.get_active_id()
        self.begin(AGENTS[key] + " · 응답 준비 중", key)

    def begin(self, title, key):
        self.preparing = True
        self.headline.set_text(title)
        self.refresh()
        Thread(target=self.interpret, args=(key, self.entry.get_text(), self.gate.snapshot()), daemon=True).start()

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
                self.entry.set_text(response)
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
        self.count.set_text(f"대기 {len(items)}건")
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
            widget.set_sensitive(available)
        self.new_mission.set_sensitive(available and "workspace" in self.engine.apps)
        watching_allowed = self.gate.snapshot() is not None and not (
            self.running and self.running.action == "mission")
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
            scope = isinstance(cmd, Mission)
            self.scope.set_min_content_height(164 if scope else 80)
            self.apply.set_label("범위 승인하고 실행" if scope else "확인하고 실행")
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
                    audience += (f"  ·  실행 모델 {AGENTS[cmd.planner]}\n"
                                 f"승인 후 최대 {LIMIT}회 자동으로 결정하며 모델 사용량이 차감될 수 있습니다.")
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
        if isinstance(command, Mission):
            if self.video_stop:
                self.toggle_video()
            self.video_label.set_text("자율 작업에서 창 영상을 확인합니다.")
            self.headline.set_text(f"{AGENTS[command.planner]}  ·  자율 작업 중")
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
        step, limit = progress.get("step", 0), progress.get("limit") or LIMIT
        phase = PHASES.get(progress.get("phase"), "진행 중")
        self.headline.set_text(f"{AGENTS.get(planner, planner)}  ·  {phase}")
        self.feedback.set_text(f"#{item.number}  {self.agent(item)} 요청  ·  실행 모델 {AGENTS.get(planner, planner)}")
        self.meter.set_fraction(min(1, max(0, step / limit)))
        activity = operation(progress.get("app"), progress.get("action"))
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
                    elif isinstance(command, Mission):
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
        if item.action == "mission":
            self.video_label.set_text("창 영상 꺼짐  ·  기기 내 분석")
        if self.gate.allows(item.epoch):
            self.headline.set_text("작업을 입력하세요")
            actor = self.agent(item)
            if isinstance(cmd, Mission):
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
        if self.running and self.running.action == "mission":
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
