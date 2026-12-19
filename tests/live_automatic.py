"""Explicit per-model automatic control on an isolated public page and a fresh calculator."""
import argparse
from contextlib import ExitStack
from dataclasses import replace
import json
import secrets
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from skydive import automatic as auto  # noqa: E402
from skydive.engine import Engine, native  # noqa: E402
from skydive.commands import Plan  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.steering import Steering  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402

HOME="https://www.python.org/"
TARGET=HOME+"about/"
GOAL=("현재 화면이 어느 사이트인지 확인해. 계산기를 열어 128+37을 계산하고, 그 사이트의 공식 소개(About) 페이지 주소를 "
      "직접 골라 전용 브라우저에서 열어 확인해 줘. 마지막에 계산 결과와 소개 페이지 제목을 한 줄로 답해. "
      "새 문서나 다른 앱은 필요 없어.")


def run(profile, *, named=False):
    if native(Plan("calculator","status")).get("running"):
        raise RuntimeError("calculator_already_open")
    left,right=101+secrets.randbelow(300),10+secrets.randbelow(75)
    expression=f"{left}+{right}"
    expected=str(left+right)
    session=auto.DesktopSession(profile)
    engine=Engine()
    engine.steering=Steering(engine.stopped)
    surfaces=[]
    initial=[]
    results=[]
    visited=[]
    created=[]
    closed=[]
    current=auto.current_window
    launch=auto.open_application
    browser=session.browser=LiveBrowser((),auto_navigation=True)
    inspect=browser.perform
    navigate=browser.navigate_public
    compute=engine.calculate

    def foreground():
        w=current()
        if w is None or not (w.pid==browser.process_id() or any(w==x for x,_ in created)):
            raise ValueError("outside_fixture")
        initial.append(w.name)
        return w

    def application(app):
        if app!="calculator":
            raise ValueError("outside_fixture")
        window,response=launch(app)
        if response.get("created"):
            created.append((window,response))
        if not any(window==x for x,_ in created):
            raise ValueError("outside_fixture")
        return window,response

    def address(url,agent="worker"):
        if url not in (HOME,TARGET,TARGET.rstrip("/")):
            raise ValueError("outside_fixture")
        result=navigate(url,agent)
        if result.get("ok"):
            visited.append(result.get("url"))
        return result

    def observe(action,**kw):
        reply=inspect(action,**kw)
        if reply.get("ok") and action=="inspect":
            visited.append(reply.get("url"))
        return reply

    def calculate(expr,**kw):
        if not created or expr!=expression:
            raise ValueError("outside_fixture")
        result=compute(expr,**kw)
        if result.get("ok"):
            results.append(expected in result["display"])
        return result

    def progress(s):
        if s["phase"]=="acting":
            print(profile,s["step"],s["app"],s["action"],flush=True)
        if s["phase"]=="thinking":
            surfaces.append(s["app"])

    start=time.monotonic()
    try:
        if not navigate(HOME).get("ok") or not browser.bring_front():
            raise RuntimeError("browser_unavailable")
        instruction=GOAL.replace("128+37",expression)
        if named:
            instruction=(f"Open Calculator and use it to calculate {expression}. Then open the About Python page "
                         "on the official Python website using the browser. Report the result and the page title.")
        request=replace(session.prepare(instruction),limit=8)
        if request.sites or request.windows:
            raise RuntimeError("unexpected_binding")
        with ExitStack() as stack:
            stack.enter_context(cleanup_test_results())
            stack.enter_context(patch.object(auto,"current_window",foreground))
            stack.enter_context(patch.object(auto,"open_application",application))
            stack.enter_context(patch.object(browser,"navigate_public",address))
            stack.enter_context(patch.object(browser,"perform",observe))
            stack.enter_context(patch.object(engine,"calculate",calculate))
            receipt=engine.perform(request,progress=progress,automatic=session)
        answer=receipt.get("summary","")
    finally:
        session.close()
        engine.close()
        for _,response in created:
            closed.append(auto.close_test_window("calculator",response))
    video=receipt.get("video",[])
    result=dict(profile=profile,named=named,model=receipt.get("model"),transport=receipt.get("transport"),
                automatic_current=bool(initial and surfaces and surfaces[0]=="browser" and video and video[0]["app"]=="browser"),
                surfaces=surfaces,launched=bool(created),calculated=any(results),about=TARGET in visited,
                closed=bool(closed and all(closed)),answer_match=expected in answer and ("python" in answer.lower() or "파이썬" in answer),
                steps=[s["action"] for s in receipt["steps"]],failures=[s["error"] for s in receipt["steps"] if "error" in s],error=receipt.get("error"),seconds=round(time.monotonic()-start,2))
    result["ok"]=receipt["ok"] and all(result[key] for key in ("automatic_current","launched","calculated","about","closed","answer_match"))
    print(json.dumps(result),flush=True)
    return result["ok"]


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",nargs="+",choices=auto.AVAILABLE,required=True)
    parser.add_argument("--named",action="store_true",help="Give the site name in English without an address.")
    args=parser.parse_args()
    failed=[]
    for profile in args.live:
        try:
            if run(profile,named=args.named):
                continue
        except Exception as e:
            print(profile,type(e).__name__,str(e) if str(e) in ("browser_unavailable","calculator_already_open","outside_fixture") else "",flush=True)
        failed.append(profile)
    print("failed",failed,flush=True)
    raise SystemExit(bool(failed))
