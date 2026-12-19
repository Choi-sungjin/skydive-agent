"""Physical speech from an allowlisted human recording, during an independent app observation."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from skydive import automatic as auto, listening  # noqa: E402
from skydive.commands import Plan  # noqa: E402
from skydive.engine import Engine, native  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.steering import Steering  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402

PUBLIC="https://www.python.org/about/"
GOAL=("지금 보이는 웹페이지 제목이나 큰 제목을 알려줘. 추가로 앱 이름을 말하면 그 앱을 열어 확인한 뒤 "
      "처음 창으로 돌아와 제목을 다시 확인해. 다른 앱이나 사이트를 열지 마. 제목과 실행한 앱 이름을 함께 답해줘.")


def run(profile,path):
    if native(Plan("calculator","status")).get("running"):
        raise RuntimeError("calculator_already_open")
    engine=Engine()
    session=auto.DesktopSession(profile)
    steering=engine.steering=Steering(engine.stopped)
    ready,played,done,heard=Event(),Event(),Event(),Event()
    times={}
    errors=[]
    created=[]
    closed=[]
    surfaces=[]
    def fail(reason):
        errors.append(reason)
        engine.stopped.set()
        steering.silence(reset=True)

    def event(kind, text=""):
        if done.is_set():
            return
        if kind=="ready":
            ready.set()
        if kind=="error":
            fail(text)
            ready.set()
        if not played.is_set():
            return
        if kind=="speech_start" and "onset" not in times:
            times["onset"]=monotonic()
            steering.speaking()
        if kind=="text":
            if "onset" not in times or re.sub(r"[\s,.?!。]+","",text)!="계산기":
                fail("unexpected_speech")
                return
            times["heard"]=monotonic()
            heard.set()
            steering.submit(text,voice=True)
            listener.stop()
        if kind=="no_speech":
            fail("no_speech")
    listener=listening.Listener(event)

    def speak():
        if done.wait(.12):
            return
        played.set()
        try:
            subprocess.run(["/usr/bin/afplay",str(path)],check=True,timeout=7)
        except (OSError,subprocess.SubprocessError):
            fail("speaker_unavailable")
        if not heard.wait(8) and not done.is_set():
            fail("no_matching_speech")

    def progress(s):
        if s["phase"]=="thinking":
            surfaces.append(s["app"])
            if len(surfaces)==1 and s["app"]=="w1":
                listener.start()
                if not ready.wait(25) or errors:
                    return fail("mic_unavailable")
                Thread(target=speak,daemon=True).start()
        elif s["phase"]=="interrupted":
            times["interrupted"]=monotonic()
        elif s["phase"]=="acting":
            print(profile,s["step"],s["action"],flush=True)
            if s["action"] not in ("observe","finish","launch","switch"):
                fail("outside_fixture")

    external=LiveBrowser([PUBLIC])
    original=auto.current_window
    launch=auto.open_application
    def current():
        w=original()
        if not w or not (w.pid==external.process_id() or any(w==x for x,_ in created)):
            raise ValueError("outside_fixture")
        return w

    def application(app,**kwargs):
        if app!="calculator" or not heard.is_set() or not steering.revision:
            raise ValueError("outside_fixture")
        times["launched"]=monotonic()
        w,receipt=launch(app,**kwargs)
        if receipt.get("created"):
            created.append((w,receipt))
        if not any(w==x for x,_ in created):
            raise ValueError("outside_fixture")
        return w,receipt

    start=monotonic()
    try:
        if not external.perform("open",text=PUBLIC).get("ok") or not external.bring_front():
            raise RuntimeError("browser_unavailable")
        with ExitStack() as stack:
            stack.enter_context(cleanup_test_results())
            stack.enter_context(patch.object(auto,"current_window",current))
            stack.enter_context(patch.object(auto,"open_application",application))
            result=engine.perform(session.prepare(GOAL),progress=progress,automatic=session)
    finally:
        done.set()
        listener.stop()
        session.close()
        engine.close()
        external.close()
        for _,receipt in created:
            closed.append(auto.close_test_window("calculator",receipt))
    metrics={b+"_ms":round((times[b]-times[a])*1000) for a,b in (
        ("onset","interrupted"),("onset","heard"),("heard","launched")) if a in times and b in times}
    answer=result["summary"]
    page=("python" in answer.casefold() or "파이썬" in answer)
    back="w2" in surfaces and "w1" in surfaces[surfaces.index("w2")+1:]
    ok=bool(result["ok"] and page and back and heard.is_set() and "interrupted" in times and
            closed and all(closed) and not errors)
    print(json.dumps(dict(profile=profile,model=result["model"],ok=ok,source="physical_mic",
            initial_screen=surfaces[:1]==["w1"],surfaces=surfaces,heard=heard.is_set(),page=page,
            launched=bool(created),back=back,closed=bool(closed and all(closed)),seconds=round(monotonic()-start,1),
            error=errors[0] if errors else result.get("error"),**metrics)),flush=True)
    return ok


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--live",nargs="+",choices=auto.AVAILABLE,required=True)
    p.add_argument("--audio",type=Path,required=True)
    options=p.parse_args()
    path=options.audio.resolve(strict=True)
    if not path.is_file() or path.suffix.lower()!=".wav" or path.stat().st_size>2_000_000:
        raise SystemExit("Short public WAV of the word 계산기 required.")
    failed=[]
    for name in options.live:
        try:
            if run(name,path):
                continue
        except Exception as e:
            print(name,type(e).__name__,flush=True)
        failed.append(name)
    print("failed",failed,flush=True)
    raise SystemExit(bool(failed))
