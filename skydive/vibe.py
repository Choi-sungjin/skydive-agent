"""Private local pipe to the floating AppKit composer. No remote event injection."""
import json
import os
from pathlib import Path
from queue import Queue, Full
import re
import subprocess
from threading import Event, Thread
from time import monotonic

from . import automatic, drivers, frame_media, listening
from .commands import parse, valid_prose
from .hangul import compose
from .identity import badge
from .profiles import choices
from .ipc import _unique_object
from .steering import voice_control


PANEL = Path(__file__).resolve().parents[1] / ".build/Skydive Input.app/Contents/MacOS/SkydiveInput"
POLICY = """You are a desktop assistant in a small floating text field. Never run tools or access files.
No computer operations have been performed and no window has been shared. If the user asks you to operate
or look at their computer, open an app, visit a website or edit a local file, return only <SCREEN>.
The local user will select which window to share. Do not guess what is on their desktop.
For questions and writing, respond directly and concisely in the user's language. No status preamble.
The messages below are a text conversation with the user."""
CHOICES = choices(drivers.AGENTS)


def reply(profile, history, message, cancelled):
    """Only plain text or a request for local review. Model output can never authorize actions."""
    from .decisions import Planner
    if not valid_prose(message) or profile not in drivers.AGENTS or profile=="local":
        raise ValueError("invalid_request")
    if cancelled.is_set():
        raise ValueError("cancelled")
    prompt = POLICY + "\n" + json.dumps(dict(previous=history[-4:],user=message),ensure_ascii=False)
    if profile in drivers.DIRECT:
        with Planner(profile,cancelled) as planner:
            text = planner.session.ask(prompt)
    elif profile in frame_media.PROFILES:
        text, model = frame_media.ask(profile,prompt,None,cancelled)
        if not model:
            raise ValueError("model_not_confirmed")
    else:
        raise ValueError("invalid_request")
    if cancelled.is_set():
        raise ValueError("cancelled")
    if not isinstance(text,str) or not text.strip():
        raise ValueError("empty_answer")
    return text.strip()[:6000]


def event(raw):
    data = json.loads(raw,object_pairs_hook=_unique_object)
    if type(data) is not dict or not isinstance(data.get("op"),str):
        raise ValueError("invalid_event")
    op = data["op"]
    if op.startswith("lip_"):
        from .lip_editor import valid_event
        if not valid_event(data):
            raise ValueError("invalid_event")
        return data
    if op in ("send","screen","watch") and set(data)=={"op","text"} and type(data["text"]) is str:
        if (op=="screen" and data["text"]=="") or valid_prose(data["text"]):
            return data
    if (op=="select" and set(data)=={"op","model"} and isinstance(data["model"],str)
            and data["model"] in drivers.AGENTS):
        return data
    if op=="auto" and set(data)=={"op","model"} and data["model"] in automatic.AVAILABLE:
        return data
    if op=="hotkeys" and set(data)=={"op","preset"} and data["preset"] in ("default","alternate","off"):
        return data
    if op=="language" and set(data)=={"op","language"} and data["language"] in ("ko","en"):
        return data
    if op in ("ready","details","mic","stop","resume","hide","quit","manual","warm","warm_muse","reopen","permissions") and len(data)==1:
        return data
    raise ValueError("invalid_event")


def permission_hint(ax,screen,terminal):
    if ax is None or screen is None:
        return "기기 권한을 확인하지 못했습니다. 설치 상태를 확인하세요."
    names = [name for name, ok in (("손쉬운 사용",ax), ("화면 기록",screen)) if not ok]
    if not names:
        return ""
    host="터미널" if terminal=="Apple_Terminal" else "실행 앱"
    return f"{host}의 {' · '.join(names)} 권한이 필요합니다. 메뉴에서 설정을 확인하세요."


class Vibe:
    def __init__(self,desk):
        from gi.repository import GLib
        self.desk = desk
        self.idle = GLib.idle_add
        self.child = self.chat = self.recorder = self.previous = None
        self.updates = Queue(maxsize=24)
        self.session = None
        self.history = []
        self.lip = None
        self.profile = None
        self.answer = self.note = ""
        self.started = False
        self.language = "ko"
        self.show_on_ready = False
        self.permission_hint = ""
        self.probing = False
        self.closing = False

    def start(self):
        from gi.repository import GLib
        try:
            env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin"}
            if os.environ.get("SKYDIVE_START_HIDDEN") == "1":
                env["SKYDIVE_START_HIDDEN"]="1"
            self.child = subprocess.Popen([PANEL],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,env=env)
        except OSError:
            return False
        for f in (self._reader,self._writer):
            Thread(target=f,daemon=True).start()
        GLib.timeout_add_seconds(6,self.check_ready)
        self.check_permissions()
        return True

    def check_permissions(self, *, manual=False):
        """Probe the actual helper identity. Never request TCC access or read a window."""
        if self.closing or self.probing:
            return
        self.probing=True
        def worker():
            from .engine import native, Plan
            from .video import availability
            try:
                ax=native(Plan("editor","status")).get("accessibility")
                screen=availability().get("permission")
                hint=permission_hint(ax,screen,os.getenv("TERM_PROGRAM"))
            except (OSError,RuntimeError,ValueError,AttributeError):
                hint="기기 권한을 확인하지 못했습니다. 설치 상태를 확인하세요."
            self.idle(done,hint)
        def done(hint):
            self.probing=False
            if not self.closing:
                self.permission_hint=hint
                if manual and not self.desk.running:
                    self.note=hint or "손쉬운 사용 · 화면 기록 확인 완료"
                self.sync()
            return False
        Thread(target=worker,daemon=True,name="Skydive access status").start()

    def check_ready(self):
        if not self.started and not self.closing:
            self.fallback()
        return False

    def _reader(self):
        try:
            while not self.closing:
                raw=self.child.stdout.readline(32769)
                if not raw or len(raw)>32768 or not raw.endswith(b"\n"):
                    break
                try:
                    data=event(raw)
                except (ValueError,RecursionError):
                    continue
                self.idle(self.receive,data)
        finally:
            self.idle(self.fallback)

    def _writer(self):
        try:
            while (data:=self.updates.get()) is not None:
                self.child.stdin.write(data)
                self.child.stdin.flush()
        except (ValueError,OSError):
            self.idle(self.fallback)

    def post(self,op,**values):
        if not self.closing:
            try:
                self.updates.put_nowait((json.dumps(dict(op=op,**values),ensure_ascii=False)+"\n").encode())
            except Full:
                self.fallback()

    def sync(self):
        if not self.started or self.closing:
            return
        desk=self.desk
        live=desk.live_desk.active
        key=desk.model.get_active_id()
        if key != self.profile:
            self.close_lips()
            if self.session and self.session.profile!=key:
                self.disable_auto()
            self.history.clear()
            self.profile=key
            self.answer=""
        listening_now=bool(self.recorder or desk.live_desk.listener)
        answer=self.answer
        status=self.note or "입력 대기"
        if desk.running:
            status=desk.headline.get_text()
            if live and isinstance(status,str):
                status=status.split("  ·  ",1)[-1]
            if live and desk.live_desk.controller.paused:
                status="일시정지 · 계속 또는 새 지시"
            elif live and desk.live_desk.controller.pending:
                status="발화 감지 · 다음 동작 보류"
            elif live and desk.live_desk.controller.revision:
                status=f"변경 {desk.live_desk.controller.revision} · {status}"
            if live:
                c=desk.live_desk.controller
                if isinstance(c.views,tuple) and c.views and not c.paused and not c.pending:
                    if c.observation:
                        answer=c.observation
                    if c.cue_label and monotonic()<c.cue_until:
                        from .bridge import TASKS
                        status=f"‘{c.cue_label[:10]}’ → {TASKS.get(c.cue_move,c.cue_move)}"
                    else:
                        status=f"실시간 {len(c.views)}창 · {status}"
        elif (not self.recorder and self.session and self.session.loader and self.session.loader.is_alive()):
            status=f"{badge(key)} 준비 중 · 지금 입력 가능"
        elif self.session and self.session.preparing_muse and self.note=="모델 준비 중" and not self.recorder:
            status="모델 준비 완료" if self.session.loaded else "준비 실패 · 로컬 설치 확인"
        elif self.chat:
            status="답변을 작성하는 중…"
        elif self.recorder:
            status=self.note or "마이크 준비 중…"
        elif desk.gate.snapshot() is None:
            status="중지됨 · 다시 시작"
        state=dict(choices=CHOICES,model=key,status=status[:128],answer=answer,
                   automatic=bool(self.session and not self.session.revoked.is_set()),
                   automaticAvailable=key in automatic.AVAILABLE and automatic.HOST.is_file(),
                   running=bool(desk.running),live=live,busy=bool(self.chat or desk.preparing),
                   listening=listening_now,armed=desk.gate.snapshot() is not None,
                   pending=len(desk.inbox.pending()),voice="Whisper" if desk.audio.get("fallback") else "Mac")
        if self.permission_hint and not (desk.running or self.chat or self.recorder) and desk.gate.snapshot() is not None:
            state["status"]=self.permission_hint
        state.update(speechLanguage=self.language,permissionHint=self.permission_hint,
                     prepareHint=("선택한 모델은 처음 실행할 때 메모리를 많이 사용합니다. 메뉴에서 미리 준비할 수 있습니다."
                                  if key == frame_media.MUSE else ""),
                     preparing=bool(self.session and self.session.loader and self.session.loader.is_alive()))
        state.update(desk.shortcut_state())
        if state!=self.previous:
            self.previous=state
            self.post("state",**state)

    def receive(self,data):
        if self.closing:
            return False
        try:
            self.handle(data)
        finally:
            self.sync()
        return False

    def close_lips(self):
        if self.lip is not None:
            self.lip.close()

    def lip_allowed(self):
        desk=self.desk
        return not (self.recorder or self.chat or desk.live_desk.listener or desk.preparing
                    or desk.dialog or self.closing or (desk.running and not desk.live_desk.active))

    def disable_auto(self):
        session,self.session = self.session,None
        if session:
            session.revoked.set()
            self.mute()
            self.desk.jobs.put(session)  # The desktop worker owns Playwright.
            self.note="자동 모드 꺼짐"
            self.history.clear()

    def automatic_send(self,value,*,listener=None):
        desk=self.desk
        session=self.session
        if (not session or session.revoked.is_set() or session.profile!=desk.model.get_active_id()
                or not valid_prose(value) or self.closing or desk.running or desk.dialog or desk.preparing
                or desk.gate.snapshot() is None or self.chat or self.recorder or self.lip):
            return False
        try:
            session.pin()
            command=session.prepare(value)
        except ValueError:
            self.note="현재 창을 확인하지 못했습니다."
            return False
        response=desk.inbox.handle(dict(op="submit",agent="local",command=command.wire()))
        if not response.get("ok"):
            self.note="요청을 접수하지 못했습니다."
            return False
        number=response["request"]["number"]
        item=next((row for row in desk.inbox.pending() if row.number==number),None)
        if not item or item.command!=command:
            self.note="새 요청을 확인하지 못했습니다."
            return False
        desk.local_names[number]="사용자"
        if listener is not None:
            desk.listen_jobs.add(number)
        # Direct claim of the exact local object. A remote queued ticket cannot
        # acquire the auto grant, even if its agent label happens to be 'local'.
        desk.approve(automatic_session=session,exact=item,listener=listener)
        if desk.running is not item:
            desk.inbox.reject(item)
            desk.listen_jobs.discard(number)
            self.note="작업이 시작되지 않았습니다."
            return False
        return True

    def handle(self,data):
        desk=self.desk
        op=data["op"]
        if op=="ready":
            self.started=True
            desk.window.hide()
            if self.show_on_ready:
                self.sync()
                self.post("show")
            return
        if not self.started:
            return
        if op=="lip_open":
            if not self.lip and self.lip_allowed():
                from .lip_editor import LipEditor
                self.lip=LipEditor(self,data["session"])
                self.lip.open()
            else:
                self.post("lip_closed",session=data["session"])
            return
        if op.startswith("lip_"):
            if self.lip:
                self.lip.handle(data)
            return
        if self.lip:
            if op in ("hide","stop","quit","manual","details","reopen"):
                self.close_lips()
            elif op not in ("permissions","hotkeys"):
                return
        if op=="reopen":
            desk.present_prompt()
            return
        if op=="permissions":
            self.check_permissions(manual=True)
            return
        if op=="hotkeys":
            if not desk.set_hotkeys(data["preset"]):
                self.note="단축키 설정을 저장할 수 없습니다."
            self.previous=None
            return
        if op=="language":
            if not (self.recorder or self.chat or desk.live_desk.listener or desk.running or desk.preparing):
                self.language=data["language"]
                self.note="음성 인식 · " + ("한국어" if self.language=="ko" else "English")
            return
        if op in ("auto","manual"):
            self.previous=None
            if op=="manual":
                self.disable_auto()
                if desk.running:
                    desk.stop()
            elif (not self.session and not self.chat and not self.recorder and not desk.running and
                  not desk.dialog and not desk.preparing and desk.gate.snapshot() is not None
                  and data["model"]==desk.model.get_active_id() and data["model"] in automatic.AVAILABLE
                  and automatic.HOST.is_file()):
                self.session=automatic.DesktopSession(data["model"])
                self.session.preload()
                self.note="자동 켜짐 · 지시를 입력하고 Enter 또는 마이크"
                self.history.clear()
                self.answer=""
            return
        if op=="quit":
            desk.shutting_down=True
            desk.quit()
            return
        if op=="hide":
            self.mute()
            return
        if op=="details":
            self.mute()
            self.post("hide")
            if desk.dialog:
                desk.dialog.present()
            elif desk.window.get_visible() and not desk.inbox.pending():
                desk.window.hide()
            else:
                desk.present_desk()
            return
        if op=="stop":
            # Repeated Escape must never reopen the gate or resume an old task.
            if self.chat and not self.session:
                self.cancel()
            elif desk.gate.snapshot() is not None:
                desk.stop()
            return
        if op=="resume":
            if (desk.gate.snapshot() is None and not desk.running and not desk.preparing
                    and not self.recorder and not self.chat and not desk.live_desk.listener):
                self.note="입력 대기 · 자동 모드는 필요할 때 다시 켜세요."
                self.answer=""
                desk.toggle()
            return
        if desk.gate.snapshot() is None or desk.dialog or desk.preparing:
            if op == "select":
                self.previous = None
            return
        if op in ("warm","warm_muse"):
            if (self.session and self.session.profile==frame_media.MUSE==desk.model.get_active_id()
                    and not (desk.running or self.chat or self.recorder or desk.live_desk.listener)
                    and self.session.warm_muse()):
                self.note="모델 준비 중"
            return
        if op=="mic":
            if desk.live_desk.active:
                desk.live_desk.toggle()
            elif not desk.running and not self.chat:
                self.dictate()
            return
        if op=="select":
            self.previous=None
            if not (desk.running or self.chat or self.recorder or desk.live_desk.listener or desk.live_desk.active):
                desk.model.set_active_id(data["model"])
                self.note=""
            return
        if op=="watch":
            if self.session and not desk.live_desk.active:
                goal=compose(data["text"].strip())
                if self.automatic_send("연속 관찰 "+goal):
                    self.post("accepted",text=data["text"])
            return
        if op not in ("send","screen"):
            return
        original=data["text"]
        value=compose(original.strip())
        if desk.live_desk.active and value:
            result=desk.live_desk.controller.submit(value)
            desk.live_desk.reply(result,value)
            if result not in ("closed","invalid","full"):
                self.post("accepted",text=original)
            return
        if desk.running or self.chat or self.recorder:
            return
        key=desk.model.get_active_id()
        if op=="send" and self.session and value:
            if self.automatic_send(value):
                self.post("accepted",text=original)
            return
        if op=="screen" or re.search(r"https://",value,re.I):
            desk.from_bar(original)
            return
        if not value:
            return
        if key=="local":
            try:
                command=parse(value)
            except ValueError:
                self.note="모델을 선택하거나 화면 작업을 시작하세요."
                self.answer="모델을 선택하고 자동을 켠 뒤 할 일을 입력하세요."
            else:
                desk.prepared(key,desk.gate.snapshot(),command,None)
                if desk.inbox.pending():
                    self.post("accepted",text=original)
                    desk.present_desk()
            return
        self.answer=""
        self.note=""
        self.chat=token=Event()
        history=self.history.copy()
        def run():
            try:
                answer=reply(key,history,value,token)
            except Exception:
                answer=None
            self.idle(self.chat_done,key,token,original,answer)
        Thread(target=run,daemon=True,name="Skydive conversation").start()

    def chat_done(self,key,token,original,answer):
        if self.closing or token is not self.chat or token.is_set():
            return False
        self.chat=None
        if self.desk.model.get_active_id()!=key:
            self.sync()
            return False
        if not answer:
            self.note="모델 연결을 확인하세요. 입력은 유지했습니다."
        elif answer=="<SCREEN>":
            self.desk.from_bar(original)
        else:
            self.note="답변 완료 · 이어서 입력하세요."
            self.history=(self.history+[(original,answer[:1400])])[-4:]
            self.answer=answer
            self.post("accepted",text=original)
            self.desk.last_readable=answer
            self.desk.output.set_text(answer)
        self.sync()
        return False

    def dictate(self):
        if self.recorder:
            self.mute()
            return
        self.note=""
        def callback(kind,text):
            # Freeze delivery before the GTK hop. The input process continues
            # recognizing follow-ups until the exact approved job takes over.
            if kind=="text" and not listener.hold():
                return
            self.idle(self.speech,listener,kind,text)
        self.recorder=listener=(listening.Listener(callback, language="en") if self.language=="en" else listening.Listener(callback))
        listener.start()

    def speech(self,listener,kind,text):
        if listener is not self.recorder or self.closing:
            return False
        if kind=="text":
            self.recorder=None
            try:
                if self.session and (voice_control(text)=="cancelled" or text.strip()=="취소"):
                    self.disable_auto()
                    self.note="자동 모드를 껐습니다."
                elif not self.session or not self.automatic_send(compose(text.strip()),listener=listener):
                    self.post("draft",text=text)
                    self.note="받아쓰기 완료 · Enter로 보내기"
            finally:
                if self.desk.live_desk.listener is not listener:
                    listener.stop()
        elif kind=="ready" or kind=="no_speech":
            self.note="듣는 중 · 다시 누르면 종료"
        elif kind=="speech_start":
            self.note="음성 인식 중…"
        elif kind in ("error","closed"):
            if kind=="error":
                from .live_desk import ERRORS
                self.note=ERRORS.get(text,"마이크와 로컬 음성 모델을 확인하세요.")
            self.mute()
        self.sync()
        return False

    def mute(self):
        self.close_lips()
        if self.recorder:
            self.recorder.stop()
            self.recorder=None
            if self.note in ("음성 인식 중…","듣는 중 · 다시 누르면 종료"):
                self.note=""
        if self.desk.live_desk.listener:
            self.desk.live_desk.stop_audio()

    def cancel(self):
        self.disable_auto()
        self.mute()
        if self.chat:
            self.chat.set()
            self.chat=None
            self.note="요청을 취소했습니다."
        self.sync()

    def fallback(self):
        if not self.closing:
            self.close()
            self.desk.bar=None
            self.desk.present_desk()
        return False

    def close(self):
        if self.closing:
            return
        self.closing=True
        self.cancel()
        self.history.clear()
        try:
            self.updates.put_nowait(None)
        except Full:
            pass
        if self.child:
            if self.child.poll() is None:
                self.child.terminate()
                try:
                    self.child.wait(1)
                except subprocess.TimeoutExpired:
                    self.child.kill()
                    self.child.wait()
