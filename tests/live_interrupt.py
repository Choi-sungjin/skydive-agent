"""Explicit, bounded speech-interruption test on a public website.

--microphone plays a human recording through the default output. Only an
allowlisted phrase can leave local STT. --recording runs a separate file-only
test through the production streaming recognizer and is never a mic claim.
--foreground uses the session's own live Chrome process as the current desktop
target and checks its exit separately from the three document/Finder windows.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from skydive import listening, frame_media, automatic  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402
from skydive.engine import Engine  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.live_scope import LIVE_PLANNERS, live_goal  # noqa: E402
from skydive.steering import Steering  # noqa: E402

PUBLIC = "https://www.python.org/about/"
GOAL = ("첫 번째 허용 사이트를 열고 첫 화면 제목이나 주제를 읽어 한 줄로 답하세요. "
        "추가 음성 지시가 들어오면 그 한국어 문구를 답변 맨 앞에 그대로 붙이세요. "
        "Use open with site 1. On the visible page finish with the latest spoken phrase followed by "
        "the page title. No clicks or other sites.")
KOREAN_GOAL = ("첫 번째 사이트를 열고 페이지 제목을 확인해 주세요. 사이트를 연 다음에는 누르거나 이동하지 마세요. "
               "제가 이어서 말하는 한글 문구를 번역 없이 첫머리에 그대로 넣고 뒤에 사이트 제목을 붙여 한 줄로 답하세요.")
DOCUMENT_GOAL = ("첫 번째 허용 사이트를 열고 화면에 보이는 제목을 확인하세요. 추가 지시가 없으면 제목만 답하고 마치세요. "
                 "추가 음성 문구가 들어온 경우에는 작업을 바꿔 주세요. 그 문구를 한국어 그대로 첫 줄에 쓰고 "
                 "둘째 줄에는 사이트 제목을 넣은 메모를 만들어 주세요. 브라우저로 돌아가서 대조하고 "
                 "메모를 PDF로 만들어 Finder에서 선택하세요. 새 문구와 제목을 함께 답하세요.")
AUTO_GOAL = ("지금 보이는 사이트의 영어 제목만 답해. 추가로 말하면 답만 하는 대신 그 한국어 문구 그대로와 "
             "영어 제목을 두 줄로 메모에 쓰고 원래 브라우저로 돌아와. 같은 내용으로 PDF도 만들고 "
             "그 PDF를 Finder에서 선택해. 최종 답에는 문구와 제목을 모두 적어.")
SCROLL_GOAL = ("지금 보고 있는 사이트 이름만 알려줘. 도중에 화면을 내리라는 말이 들리면 한 번만 스크롤하고 "
               "새 화면에서 사이트의 영어 이름을 확인해. 추가로 말한 단어를 한국어 원문 그대로 첫 줄에, "
               "사이트 이름을 둘째 줄에 넣어 메모를 만들고 브라우저로 돌아간 뒤 같은 내용의 PDF를 만들고 "
               "그 PDF를 Finder에서 선택해. 답변에는 메모의 두 줄을 그대로 써 줘.")
PHRASES = {"hello":"안녕하세요", "thanks":"감사합니다", "lower":"내리다"}


class FileInput:
    """Use the same VAD and Whisper worker with a public file, paced at real time."""
    def __init__(self, path, callback):
        self.path, self.callback = path, callback
        self.closed, self.cancel = Event(), Event()

    def start(self):
        data = subprocess.check_output(["ffmpeg","-loglevel","error","-i",str(self.path),"-t","5",
                                        "-ac","1","-f","f32le","-ar","48000","-"],timeout=10)
        r,w = os.pipe()
        self.source = os.fdopen(r,"rb")
        self.feed = os.fdopen(w,"wb",buffering=0)
        self.feed.write(b'{"ok":true,"format":"f32le","rate":48000}\n')
        self.data = data + bytes(48000*4)
        Thread(target=self.run,daemon=True).start()
        return self

    def run(self):
        try:
            with self.source:
                listening._worker(self.source, self.callback)
        except ValueError:
            if not self.cancel.is_set():
                self.callback("error","recognition_failed")
        finally:
            self.closed.set()

    def play(self):
        for i in range(0,len(self.data),3840):
            if self.cancel.is_set():
                return
            try:
                self.feed.write(self.data[i:i+3840])
            except (ValueError, OSError):
                return
            if self.cancel.wait(.02):
                return

    def stop(self):
        self.cancel.set()
        self.feed.close()


def trial(profile, path, phrase, microphone, documents=False, korean=False, auto=False, preload=False):
    engine = Engine()
    control = engine.steering = Steering(engine.stopped)
    request = live_goal(dict(planner=profile,goal=DOCUMENT_GOAL if documents else KOREAN_GOAL if korean else GOAL,frames=profile in frame_media.PROFILES,
                             sites=[PUBLIC],start_on_target=True,limit=12 if documents else 7,documents=documents,read_only=not documents))
    session = automatic.DesktopSession(profile) if auto else None
    browser_pid = None
    if session:
        request = session.prepare(SCROLL_GOAL if phrase==PHRASES["lower"] else AUTO_GOAL)
    heard, ready, played, done = Event(), Event(), Event(), Event()
    times = {}
    listener_started = False
    errors = []
    def event(kind, text=""):
        if done.is_set():
            return
        if kind == "ready":
            ready.set()
        elif kind == "speech_start" and played.is_set():
            if "onset" not in times:
                times["onset"] = time.monotonic()
                control.speaking()
                times["signal"] = time.monotonic()
        elif kind == "text" and played.is_set():
            if "onset" not in times or re.sub(r"[\s,.?!。]+","",text) != phrase:
                errors.append("phrase_mismatch")
                engine.stopped.set()
                control.silence(reset=True)
                return
            times["heard"] = time.monotonic()
            heard.set()
            control.submit(text,voice=True)
            if microphone:
                listener.stop()
        elif kind == "no_speech" and "onset" in times and not heard.is_set():
            errors.append("no_speech")
            engine.stopped.set()
            control.silence(reset=True)
        elif kind == "error":
            errors.append(text)
            ready.set()
            engine.stopped.set()
            control.silence(reset=True)

    def play():
        if done.wait(.12):
            return
        times["play"]=time.monotonic()
        played.set()
        if microphone:
            try:
                subprocess.run(["/usr/bin/afplay",str(path)],timeout=9,check=True)
            except (OSError, subprocess.SubprocessError):
                errors.append("playback_failed")
                engine.stopped.set()
                return
        else:
            listener.play()
        if not heard.wait(9) and not done.is_set():
            errors.append("no_matching_voice")
            engine.stopped.set()

    def update(s):
        nonlocal listener_started
        if auto and s["phase"] in ("verified","retry","thinking","interrupted"):
            print(profile,round(time.monotonic()-started,2),s["phase"],s.get("action"),s.get("app"),flush=True)
        if auto and s["phase"]=="acting":
            if s["action"] not in ("observe","finish","blocked") and (
                    not heard.is_set() or s["action"] not in ("note","pdf","switch","reveal","scroll")):
                errors.append("outside_fixture")
                engine.stopped.set()
        if s["phase"]=="verified" and s.get("revision"):
            if s["action"]=="scroll":
                times.setdefault("scrolled",time.monotonic())
            if s["action"] in ("note","pdf","reveal","switch"):
                times.setdefault("visible",time.monotonic())
            if s["action"]=="finish":
                times["complete"]=time.monotonic()
        if s["phase"]=="thinking" and s["app"]=="browser" and not listener_started:
            listener_started = True
            listener.start()
            if not ready.wait(20) or errors:
                engine.stopped.set()
                return
        if s["phase"]=="acting" and s.get("revision") and "action" not in times:
            times["action"]=time.monotonic()
        if s["phase"] == "thinking" and s["app"] == "browser" and "thinking" not in times:
            times["thinking"] = time.monotonic()
            Thread(target=play,daemon=True).start()
        if s["phase"] == "interrupted":
            times["interrupted"] = time.monotonic()
        if s.get("revision") and s["phase"]=="thinking":
            times.setdefault("resumed",time.monotonic())

    original = LiveBrowser.perform
    def safe(browser, action, **kwargs):
        if action not in ("open","inspect","refresh","scroll") or (action=="open" and kwargs.get("text")!=PUBLIC):
            raise ValueError("outside_fixture")
        return original(browser,action,**kwargs)

    listener = listening.Listener(event) if microphone else FileInput(path,event)
    started=time.monotonic()
    try:
        with cleanup_test_results() as cleanup, ExitStack() as stack:
            if session:
                if preload:
                    session.preload()
                browser=session.browser=LiveBrowser((),auto_navigation=True)
                if not browser.navigate_public(PUBLIC, agent=profile).get("ok") or not browser.bring_front():
                    raise RuntimeError("browser_unavailable")
                browser_pid=browser.process_id()
                original_current=automatic.current_window
                def current():
                    active=original_current()
                    if not active or active.pid!=browser_pid:
                        raise ValueError("outside_fixture")
                    return active
                stack.enter_context(patch.object(automatic,"current_window",current))
                stack.enter_context(patch.object(automatic,"open_application",side_effect=ValueError("outside_fixture")))
                stack.enter_context(patch.object(LiveBrowser,"navigate_public",side_effect=ValueError("outside_fixture")))
                session.pin()
            stack.enter_context(patch.object(LiveBrowser,"perform",safe))
            receipt=engine.perform(request,progress=update,automatic=session)
            times["ended"]=time.monotonic()
            if documents:
                from skydive.artifacts import _native
                root = Path.home()/".local/share/skydive-agent/missions"
                artifacts = receipt.get("artifacts",{})
                matched = False
                if {"note","pdf"} <= artifacts.keys():
                    note, pdf = (root/artifacts[k] for k in ("note","pdf"))
                    if note.resolve() == note and pdf.resolve() == pdf and note.parent == pdf.parent:
                        text = note.read_text()
                        verified = _native("verify",folder=pdf.parent.name,file=pdf.name,text=text)
                        matched = phrase in text and "python" in text.casefold() and verified.get("verified") is True
    finally:
        done.set()
        if listener_started:
            listener.stop()
            listener.closed.wait(3)
        if session:
            session.close()
        engine.close()
    answer=receipt.get("summary","")
    timestamps={end+"_ms":round(1000*(times[end]-times[start])) for start,end in (
        ("play","onset"),("onset","signal"),("onset","interrupted"),("onset","heard"),("heard","resumed"),
        ("heard","action"),("heard","scrolled"),("heard","visible"),("heard","complete"),("heard","ended"))
        if end in times and start in times}
    video=receipt.get("video",[])
    visual=profile in LIVE_PLANNERS
    result=dict(profile=profile,task="documents" if documents else "korean" if korean else "bilingual",
             source="physical_mic" if microphone else "human_recording",
             seconds=round(time.monotonic()-started,2),stt_match=heard.is_set(),reply_match=phrase in answer,
             page_match="python" in answer.casefold() or "파이썬" in answer,interrupted="interrupted" in times,**timestamps,
             preview_frames=control.samples,model=receipt.get("model"),transport=receipt.get("transport"),
             frames=[v["frames"] for v in video],fps=[v["fps"] for v in video],
             age_ms=[v.get("age_ms") for v in video],steps=[s["action"] for s in receipt.get("steps",[])],
             error=errors[0] if errors else receipt.get("error"))
    result["ok"]=bool(receipt["ok"] and heard.is_set() and result["reply_match"] and result["page_match"]
                      and result["interrupted"] and control.received==1 and "resumed" in times
                      and "action" in times and "onset" in times and not errors and
                      (not visual or (control.samples and video and all(v.get("realtime") for v in video))))
    if documents:
        apps = [v["app"] for v in video]
        back = "editor" in apps and "browser" in apps[apps.index("editor")+1:]
        result.update(surfaces=apps,note_pdf_match=matched,returned_to_page=back,
                      windows_closed=cleanup.get("closed"),cleanup_verified=cleanup.get("ok"))
        result["ok"] = bool(result["ok"] and matched and back and "preview" in apps and cleanup["ok"]
                            and {"note","pdf","finder"} <= set(receipt["verified"]))
    if auto:
        if preload:
            result["preloaded"]=session.loaded
        steps = receipt.get("steps",[])
        apps = [s["app"] for s in steps if s["ok"] and s["action"] in ("switch","note","pdf","reveal")]
        returned = "note" in apps and "browser" in apps[apps.index("note")+1:]
        closed = False
        if browser_pid and browser_pid > 1:
            for _ in range(20):
                try:
                    os.kill(browser_pid,0)
                except ProcessLookupError:
                    closed=True
                    break
                time.sleep(.1)
        result.update(task="foreground_documents",app_steps=apps,returned_to_page=returned,
                      finder_target=receipt.get("finder_target"),
                      browser_closed=closed,delivery=any(s.get("origin")=="delivery" for s in steps),
                      retry_errors=[s["error"] for s in steps if "error" in s],
                      seconds=round(times["ended"]-started,2))
        result["ok"]=bool(receipt["ok"] and result["reply_match"] and result["page_match"]
                         and result["interrupted"] and heard.is_set() and control.received==1 and not errors
                         and "visible" in times and "complete" in times and "resumed" in times
                         and control.samples and video and video[0]["app"]=="browser" and all(v.get("realtime") for v in video)
                         and matched and returned and "pdf" in apps and "finder" in apps and closed and cleanup["ok"]
                         and result["finder_target"]=="pdf"
                         and {"note","pdf","finder"} <= set(receipt["verified"]))
        if phrase==PHRASES["lower"]:
            result["task"]="foreground_scroll_documents"
            result["scroll_checked"]=bool("scrolled" in times and steps and steps[0].get("origin")=="local"
                                          and steps[0]["action"]=="scroll" and steps[0]["ok"]
                                          and result["steps"].count("scroll")==1)
            result["ok"]=result["ok"] and result["scroll_checked"]
    print(json.dumps(result),flush=True)
    return result["ok"]


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",nargs="+",choices=LIVE_PLANNERS,required=True)
    sources=parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--microphone",action="store_true")
    sources.add_argument("--recording",action="store_true")
    goals=parser.add_mutually_exclusive_group()
    goals.add_argument("--documents",action="store_true")
    goals.add_argument("--korean",action="store_true")
    goals.add_argument("--foreground",action="store_true")
    parser.add_argument("--audio",type=Path,required=True)
    parser.add_argument("--preload", action="store_true")
    parser.add_argument("--phrase",choices=PHRASES,default="hello")
    args=parser.parse_args()
    if args.phrase=="lower" and not args.foreground:
        parser.error("the spoken scroll check requires --foreground")
    if args.preload and (not args.foreground or set(args.live)!={frame_media.LOCAL}):
        parser.error("--preload requires --foreground and ollama-vl")
    if args.foreground and (not args.microphone or set(args.live)-set(automatic.AVAILABLE)):
        parser.error("--foreground requires --microphone and a visual profile")
    path=args.audio.resolve(strict=True)
    if path.suffix.lower()!=".wav" or path.stat().st_size>2_000_000 or not path.is_file():
        raise SystemExit("Use a short public WAV pronunciation.")
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        os.environ["XDG_RUNTIME_DIR"]=temp
        failed=[]
        for profile in args.live:
            try:
                if trial(profile,path,PHRASES[args.phrase],args.microphone,args.documents or args.foreground,args.korean,args.foreground,args.preload):
                    continue
            except Exception as exc:
                print(profile,type(exc).__name__,flush=True)
            failed.append(profile)
        print("failed",failed)
        raise SystemExit(bool(failed))
