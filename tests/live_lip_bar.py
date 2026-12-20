"""Opt-in AppKit interaction test with simulated camera events. No devices or models."""
import json
import os
import select
import subprocess
from live_bar import PANEL, Probe, attribute, wait_for, walk
from live_profile_picker import choose, find


def exercise(bar):
    bar.state(automatic=True)
    bar.post("show")
    bar.post("draft", text="이 화면을")

    def show():
        choose(bar, "입모양 입력")
        assert select.select([bar.process.stdout], [], [], 4)[0]
        op = json.loads(bar.process.stdout.readline())
        assert op["op"] == "lip_open" and len(op["session"]) == 32
        return op["session"]

    def update(phase, choices=(), sample=False, partial=None):
        bar.post("lip_state", session=token, phase=phase, detail="영상은 저장하지 않습니다.",
                 model=True, saved=[], candidates=[dict(text=w,source="한국어") for w in choices],
                 outline=[], canSave=sample, partial=partial)

    token = show()
    update("idle")
    bar.idle()
    choose(bar,"입모양 읽기 시작")
    bar.expect("lip_start",session=token)
    update("align")
    assert attribute(find(bar, "입모양 읽기 마침"), "AXEnabled") is not False
    update("face")
    update("moving")
    for provisional in ("설명해", "정리해 줘"):
        update("stream", partial=provisional)
        wait_for(lambda: any(attribute(node, "AXRole") == "AXStaticText"
                             and attribute(node, "AXValue") == provisional
                             for w in bar.windows() for node in walk(w)), "live revision")
        bar.draft("이 화면을")
        bar.idle()
    choose(bar,"입모양 읽기 마침")
    bar.expect("lip_finish",session=token)
    update("thinking")
    update("result", ["설명해 줘", "정리해 줘"],True)
    bar.draft("이 화면을")
    bar.post("lip_draft",session=token,text="원하지 않는 명령")
    bar.draft("이 화면을")
    choose(bar,"후보 2 · 정리해 줘")
    bar.expect("lip_pick",session=token, text="정리해 줘")
    bar.post("lip_draft",session=token,text="정리해 줘")
    bar.post("lip_closed",session=token)
    bar.draft("이 화면을 정리해 줘")
    bar.idle()
    old=token
    token=show()
    assert old!=token
    update("idle")
    bar.post("lip_draft",session=old,text="이전 결과")
    find(bar,"입모양 읽기 시작")
    choose(bar, "내 단어 읽기")
    bar.expect("lip_personal", session=token)
    update("face")
    bar.click("입력창 숨기기")
    bar.expect("lip_close",session=token)
    bar.expect("hide")
    bar.post("lip_draft",session=token,text="종료 후")
    bar.post("show")
    bar.draft("이 화면을 정리해 줘")
    bar.idle()
    print("PASS UI · live revisions, manual finish, no auto-submit, Korean insertion, personal mode, hide")


if __name__=="__main__":
    with subprocess.Popen([PANEL], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                          env=dict(HOME=os.environ["HOME"],PATH="/usr/bin:/bin",
                                   SKYDIVE_START_HIDDEN="1")) as child:
        try:
            exercise(Probe(child))
        finally:
            child.stdin.close()
            try:
                child.wait(4)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(4)
