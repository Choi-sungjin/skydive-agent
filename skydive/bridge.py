"""A local command bar, named agent queue and human approval surface."""
import json
from queue import Queue
import re
import subprocess
from threading import Event, Thread

import gi

from .agent import fields
from .commands import APPS, NAMES, parse, plan
from .drivers import AGENTS, ask
from .engine import Engine, ROOT
from .identity import badge
from .inbox import Inbox
from .ipc import Server
from .safety import Gate

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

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


def summary(result):
    if not result.get("ok"):
        return "실행 확인 실패 · " + result.get("error", "unknown")
    lines = [f"{APPS[result['app']]}   /   {NAMES[result['action']]}"]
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
        self.window.set_default_size(680, 600)
        self.window.set_keep_above(True)
        bar = Gtk.HeaderBar(title="Skydive Agent", show_close_button=True)
        self.window.set_titlebar(bar)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_border_width(20)
        self.window.add(body)

        def add(view, expand=False):
            body.pack_start(view, expand, expand, 0)

        self.headline = label("작업을 입력하세요", "heading")
        self.halt = button("중지  Esc", self.toggle, "stop")
        add(row((self.headline, True), (self.halt, False)))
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
            if app != "browser":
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
        frame, self.preview = pane(80)
        add(frame)
        self.audience = label("한 건씩 검토하고 실행하세요.", "muted")
        self.apply = button("확인하고 실행", self.approve, "main")
        add(row((self.audience, True), (self.apply, False)))
        self.feedback = label("실행 결과", "live")
        add(self.feedback)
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
        self.worker = Thread(target=self.run_jobs, name="Skydive owner", daemon=True)
        self.worker.start()
        self.gate.ready()
        self.timer = GLib.timeout_add(300, self.refresh)
        self.refresh()
        self.entry.grab_focus()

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
        elif self.gate.snapshot() is not None:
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
                self.select.append(key, f"#{key}    {self.agent(item)}   ·   {APPS[item.app]}  /  {NAMES[item.action]}")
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
        self.mic.set_sensitive(available and (ROOT / ".build/dictate").is_file())
        self.changed()
        return GLib.SOURCE_CONTINUE

    def changed(self, *_):
        item = self.choices.get(self.select.get_active_id())
        cmd = item.command if item else None
        element = self.engine.selected(cmd) if cmd and cmd.index and not self.running else None
        fresh = bool(cmd and (not cmd.index or element))
        if item != self.current or not getattr(self, "rendered", False):
            self.rendered = True
            self.current = item
            if not cmd:
                message = "목록에서 다음 요청을 선택하세요." if self.choices else "에이전트의 요청이 여기에 표시됩니다."
                audience = "한 건씩 검토하고 실행하세요."
            else:
                message = cmd.describe(element["label"] if element else "")
                if not fresh:
                    message += "\n화면을 다시 읽고 새 번호로 요청하세요."
                audience = ("Atlas 팀에 결과 공유" if item.atlas else
                            "이 창에서 요청" if item.number in self.local_names else "외부 에이전트에 결과 전달")
                audience += "  ·  화면 정보가 포함될 수 있습니다."
            self.preview.set_text(message)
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
        self.headline.set_text(f"{badge(self.agent(item))}  ·  {NAMES[item.action]} 진행 중")
        self.refresh()
        self.jobs.put((item, command, self.agent(item)))

    def run_jobs(self):
        try:
            while (job := self.jobs.get()) is not None:
                item, command, agent = job
                try:
                    result = (self.engine.perform(command, agent) if self.gate.allows(item.epoch)
                              else {"ok": False, "error": "cancelled"})
                except Exception:
                    result = {"ok": False, "error": "adapter_failed"}
                GLib.idle_add(self.finish, item, result)
        finally:
            self.engine.close()

    def finish(self, item, result):
        self.running = None
        self.inbox.complete(item, result)
        if self.gate.allows(item.epoch):
            self.headline.set_text("작업을 입력하세요")
            self.feedback.set_text(f"#{item.number}  {self.agent(item)}  ·  " + ("완료" if result["ok"] else "실패"))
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
