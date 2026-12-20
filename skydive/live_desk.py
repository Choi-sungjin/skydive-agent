"""Local steering widgets. No IPC method can start a microphone or post speech."""
from threading import Lock
from time import monotonic

from . import listening
from .steering import Steering

import gi
gi.require_version("Gtk","3.0")
gi.require_version("GdkPixbuf","2.0")
from gi.repository import GdkPixbuf, GLib, Gtk  # noqa: E402



MESSAGES = {
    "paused":"일시정지 · ‘계속’ 또는 새 지시로 재개하세요.",
    "resumed":"다시 진행합니다.",
    "cancelled":"음성 또는 텍스트로 작업을 중지했습니다.",
    "full":"추가 지시 한도에 도달했습니다. 계속하거나 새 작업을 시작하세요.",
    "invalid":"지시는 1,000자 이내로 입력하세요.",
    "closed":"작업이 끝났습니다.",
}
ERRORS = {
    "microphone_permission_required":"마이크 권한을 확인하세요.",
    "microphone_silent":"입력 신호가 없습니다. MacBook 덮개를 열거나 외장 마이크를 확인하세요.",
    "microphone_unavailable":"마이크 연결을 확인하세요.",
    "on_device_unavailable":"연속 듣기에는 로컬 Whisper가 필요합니다.",
    "recognizer_busy":"음성이 겹쳤습니다. 다시 듣기를 켜 주세요.",
}


class LiveDesk:
    def __init__(self, owner):
        self.owner = owner
        self.ticket = self.controller = self.listener = None
        self.lock = Lock()
        self.timer = None
        self.last = -1
        self.image = Gtk.Image()
        self.image.set_size_request(256,160)
        self.panel = Gtk.Box(spacing=14)
        self.panel.pack_start(self.image,False,False,0)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=7)
        self.panel.pack_start(info,True,True,0)
        self.samples = Gtk.Label(xalign=0)
        self.voice = Gtk.Label(xalign=0)
        self.voice.get_style_context().add_class("operator")
        self.feedback = Gtk.Label(xalign=0,wrap=True)
        self.feedback.set_max_width_chars(35)
        self.feedback.set_lines(2)
        self.hold = Gtk.Button(label="일시정지")
        self.hold.connect("clicked",self.pause)
        for field in (self.samples,self.voice,self.feedback,self.hold):
            info.pack_start(field,False,False,0)
        self.panel.show_all()
        self.panel.set_no_show_all(True)
        self.panel.hide()
        self.panel.connect("hide", self._hidden)
        owner.window.connect("hide", self._hidden)

    def _hidden(self, *_):
        if self.listener is not None:
            self.stop_audio()

    @property
    def active(self):
        return self.controller is not None and not self.controller.closed and not self.controller.stop.is_set()

    def start(self, item, *, listen=False, listener=None):
        desk = self.owner
        self.ticket = item
        desk.engine.steering = self.controller = Steering(desk.engine.stopped)
        self.last = -1
        desk.scope.hide()
        self.panel.show()
        self.samples.set_text("승인된 창을 기다립니다." if item.command.frames or item.command.planner.startswith("gemini-")
                              else "조작 항목만 사용 · 화면 전송 꺼짐")
        self.voice.set_text("마이크 꺼짐 · 작업 중에도 지시할 수 있습니다.")
        self.feedback.set_text("추가 지시를 입력하고 Enter를 누르세요.")
        self.hold.set_label("일시정지")
        desk.prepare.set_label("추가 지시 ↵")
        desk.entry.set_placeholder_text("진행 중인 작업에 추가할 지시를 입력하세요.")
        desk.mic.set_label("실시간 듣기")
        desk.mic.set_tooltip_text("이 작업이 끝날 때까지 60초간 말이 없어도 계속 듣고, 인식한 문장을 즉시 전달합니다. 숨기거나 듣기를 끄면 종료합니다.")
        self.timer = GLib.timeout_add(120,self.paint)
        if listen:
            return self.toggle(listener=listener)
        return listener is None

    def paint(self):
        c = self.controller
        if not c:
            return False
        with c.changed:
            latest, count = c.latest, c.samples
        if not latest:
            self.image.clear()
            if self.last > 0:
                self.samples.set_text(f"창 전환 중  ·  수신 {count}프레임")
        elif self.last != count:
            self.last = count
            w,h,data = latest
            self.image.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(data),GdkPixbuf.Colorspace.RGB,False,8,w,h,w*3))
            if c.views:
                self.samples.set_text(f"{len(c.views)}개 창 · 미리보기 {count} · 모델 응답 {c.vision_turns} · 추가 전송 {c.live_updates}")
                if c.cue_label and monotonic()<c.cue_until:
                    from .bridge import TASKS
                    self.feedback.set_text(f"‘{c.cue_label}’ → {TASKS.get(c.cue_move,c.cue_move)}")
                elif c.observation:
                    self.feedback.set_text(c.observation)
            else:
                self.samples.set_text(f"실시간 미리보기  ·  수신 {count}프레임")
        return True

    def pause(self, *_):
        if self.active:
            self.reply(self.controller.submit("계속" if self.controller.paused else "잠깐"))

    def send(self):
        field = self.owner.entry
        if not self.active or field._marked:
            return
        text = field.committed().strip()
        if not text:
            return
        result = self.controller.submit(text)
        if result not in ("closed","invalid","full"):
            field.set_text("")
        self.reply(result,text)

    def reply(self, result, text=""):
        if self.controller:
            self.hold.set_label("계속" if self.controller.paused else "일시정지")
            self.feedback.set_text(MESSAGES.get(result, "새 지시  ·  " + text[:80]))
            if result == "cancelled":
                self.owner.stop()

    def toggle(self, *, listener=None):
        if self.listener:
            if listener is None:
                self.stop_audio()
            return False
        if not self.active:
            return False
        c = self.controller
        ticket = self.ticket
        c.speaking()  # wait for microphone readiness before committing another step

        def still_listening():
            # Called from the listener thread. No GTK access here. Re-check
            # object identity, not a model name or caller-supplied ticket ID.
            with self.lock:
                return (self.listener is listener and self.controller is c and ticket is not None
                        and self.ticket is ticket and self.owner.running is ticket and self.active)

        def event(kind, text=""):
            # Cancel a provider in the listener thread, even if GTK is busy.
            with self.lock:
                if self.listener is not listener or c is not self.controller or c.closed:
                    return
                status = ""
                if kind == "speech_start":
                    c.speaking()
                elif kind == "text":
                    status = c.submit(text,voice=True)
                elif kind in ("ready","no_speech"):
                    c.silence()
                elif kind in ("error","closed"):
                    c.microphone_lost()
            GLib.idle_add(self.display,listener,kind,text,status)

        reuse = listener is not None
        if not reuse:
            language = getattr(getattr(self.owner, "bar", None), "language", "ko")
            listener = listening.Listener(event, language="en") if language == "en" else listening.Listener(event)
        self.listener = listener
        c.local_microphone(True)
        self.owner.mic.set_label("듣기 끄기")
        self.owner.mic.get_style_context().add_class("recording")
        if reuse:
            # handoff immediately delivers ready and any pending speech.
            # Never acquire the desk lock here or silently reopen a closed mic.
            if not listener.handoff(event) or not self.active:
                self.stop_audio()
                return False
        if not listener.during_job(still_listening):
            self.stop_audio()
            return False
        if reuse:
            return True
        self.voice.set_text("로컬 Whisper 준비 중…")
        listener.start()
        return True

    def display(self, listener, kind, text, status):
        if self.listener is not listener:
            return False
        if kind=="error":
            message=ERRORS.get(text,"음성 입력이 끝났습니다. 장치를 확인하세요.")
            if self.controller and self.controller.paused:
                message+=" 일시정지했습니다. 새 지시를 입력하세요."
                self.hold.set_label("계속")
            self.feedback.set_text(message)
        elif kind=="closed":
            self.stop_audio()
        elif kind=="speech_start":
            self.voice.set_text("● 발화 감지  ·  다음 동작 보류 중")
        else:
            self.voice.set_text("● 듣는 중  ·  작업 종료까지 계속 듣고 즉시 전달")
            if kind=="text":
                self.reply(status,text)
        if getattr(self.owner,"bar",None):
            self.owner.bar.sync()
        return False

    def stop_audio(self):
        with self.lock:
            old, self.listener = self.listener, None
            if self.controller:
                self.controller.local_microphone(False)
                self.controller.silence(reset=True)
        if old:
            old.stop()
        self.owner.mic.get_style_context().remove_class("recording")
        self.owner.mic.set_label("실시간 듣기")
        self.voice.set_text("마이크 꺼짐  ·  텍스트로 지시할 수 있습니다.")

    def close(self):
        if not self.controller:
            return
        self.controller.finish()
        self.stop_audio()
        desk = self.owner
        desk.engine.steering = self.ticket = self.controller = None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        self.image.clear()
        self.feedback.set_text("")
        self.panel.hide()
        desk.scope.show()
        desk.mic.set_label("음성 입력")
        desk.mic.set_tooltip_text("선택한 입력란에 최대 20초 받아쓰기 · 한 번 더 누르면 마칩니다.")
        desk.entry.set_placeholder_text("어떤 일을 할까요?   예) 이 페이지에서 필요한 내용을 찾아 정리해 줘")
