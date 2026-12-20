"""Exercise a separate AppKit panel via Accessibility. Only its private pipes simulate the bridge.

Run on a Mac with pyobjc-framework-ApplicationServices and Accessibility enabled.
The test only presses buttons/menu items belonging to the child PID. No real
session, settings writer, model, clipboard, global keys or microphone is used.
"""
import json
import os
from pathlib import Path
import select
import subprocess
from time import monotonic, sleep

import ApplicationServices as ax


PANEL = Path(__file__).resolve().parents[1] / ".build/Skydive Input.app/Contents/MacOS/SkydiveInput"


def attribute(element, key):
    error, value = ax.AXUIElementCopyAttributeValue(element, key, None)
    return value if error == 0 else None


def walk(root, depth=0):
    yield root
    if depth < 10:
        for child in attribute(root, "AXChildren") or []:
            yield from walk(child, depth + 1)


def wait_for(check, name):
    end = monotonic() + 4
    while monotonic() < end:
        result = check()
        if result:
            return result
        sleep(.08)
    raise AssertionError(name)


class Probe:
    def __init__(self, process):
        self.process = process
        self.app = ax.AXUIElementCreateApplication(process.pid)
        self.expect("ready")

    def post(self, op, **fields):
        self.process.stdin.write((json.dumps(dict(op=op, **fields)) + "\n").encode())
        self.process.stdin.flush()
        sleep(.1)

    def expect(self, op, **fields):
        assert select.select([self.process.stdout], [], [], 6)[0], op
        event = json.loads(self.process.stdout.readline())
        assert event == dict(op=op, **fields), (op, event.get("op"))

    def idle(self):
        assert not select.select([self.process.stdout], [], [], .16)[0], "unexpected action"

    def state(self, *, armed=True, automatic=False, working=False, language="ko"):
        self.post("state", choices=[dict(id="demo", name="테스트")], model="demo", status="입력 대기",
                  answer="", automatic=automatic, automaticAvailable=True, armed=armed,
                  busy=False, live=working, running=working, listening=working, voice="기기", pending=0,
                  hotkeys="default", hotkeyHint="명령 키", speechLanguage=language, preparing=False,
                  prepareHint="모델 미리 준비 시험")

    def windows(self):
        return attribute(self.app, "AXWindows") or []

    def find(self, role, label, *, menu=False):
        def lookup():
            roots = [attribute(self.app, "AXExtrasMenuBar")] if menu else self.windows()
            for root in roots:
                if root is None:
                    continue
                for node in walk(root):
                    if attribute(node, "AXRole") == role and attribute(node, "AXEnabled") is not False and any(
                        label in str(attribute(node, key) or "") for key in ("AXDescription", "AXTitle", "AXHelp")
                    ):
                        return node
        return wait_for(lookup, (role, label))

    def press(self, node):
        assert ax.AXUIElementGetPid(node, None) == (0, self.process.pid)
        assert attribute(node, "AXEnabled") is not False
        # A native status menu can keep the synchronous AXPress busy
        # until its item is selected. Require the real menu and emitted
        # event below rather than trusting the return code alone.
        status = attribute(node, "AXRole") == "AXMenuBarItem"
        if status:
            ax.AXUIElementSetMessagingTimeout(node, .35)
        result = ax.AXUIElementPerformAction(node, "AXPress")
        if status and result == ax.kAXErrorCannotComplete:
            return
        assert result == 0, result

    def click(self, label):
        self.press(self.find("AXButton", label))

    def menu(self, title):
        self.press(self.find("AXMenuBarItem", "Skydive Agent", menu=True))
        self.press(self.find("AXMenuItem", title, menu=True))
        sleep(.2)

    def draft(self, value):
        wait_for(lambda: attribute(self.find("AXTextArea", "Skydive 명령 입력"), "AXValue") == value,
                 "prompt did not match")


def exercise(bar):
    original = "현재 창에서"
    text = "현재 창에서 중요한 변경 사항을 알려 줘"
    bar.state()
    assert not bar.windows()
    bar.post("show")
    bar.post("draft", text=original)
    bar.post("show")
    bar.draft(original)
    bar.click("모델과 작업 도구 펼치기")
    bar.click("화면 작업 시작")
    bar.expect("screen", text=original)
    bar.click("입력창 숨기기")
    bar.expect("hide")
    wait_for(lambda: not bar.windows(), "hide")
    bar.menu("입력창 열기")
    bar.expect("reopen")
    bar.draft(original)
    bar.post("recover", text=text, original=original)
    bar.draft(text)
    bar.post("recover", text="뒤늦게 도착한 지시", original=original)
    bar.draft(text)
    bar.menu("권한 다시 확인")
    bar.expect("permissions")
    bar.menu("English")
    bar.expect("language", language="en")
    bar.state(language="en")
    bar.menu("전역 단축키 끔")
    bar.expect("hotkeys", preset="off")
    bar.menu("보조   ")
    bar.expect("hotkeys", preset="alternate")
    print("PASS · menu reopen · Korean draft · language · shortcut presets", flush=True)
    for index in range(3):
        bar.click("선택한 모델에 자동 모드 허용")
        if not index:
            bar.click("자동 모드 취소")
            bar.idle()
            bar.click("선택한 모델에 자동 모드 허용")
        bar.idle()
        bar.click("이 모델에 자동 모드 허용")
        bar.expect("auto", model="demo")
        bar.state(automatic=True)
        bar.draft(text)
        if not index:
            bar.menu("모델 미리 준비")
            bar.expect("warm")
            bar.click("모델과 작업 도구 펼치기")
            bar.click("연속 관찰")
            bar.expect("watch", text=text)
        else:
            bar.click("보내기")
            bar.expect("send", text=text)
        bar.post("accepted", text=text)
        bar.draft("")
        bar.state(automatic=True, working=True)
        bar.click("중지  Esc")
        bar.expect("stop")
        bar.state(armed=False)
        bar.click("다시 시작")
        bar.expect("resume")
        bar.state()
        bar.menu("이전 지시 불러오기")
        bar.draft(text)
        bar.idle()
        print(f"PASS · {index + 1} · consent · submit · stop · resume · draft restore", flush=True)
    bar.post("hide")
    bar.expect("hide")
    wait_for(lambda: not bar.windows(), "final hide")


def main():
    assert ax.AXIsProcessTrusted(), "Accessibility permission required"
    with subprocess.Popen([PANEL], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                          env=dict(HOME=os.environ["HOME"], PATH="/usr/bin:/bin",
                                   SKYDIVE_START_HIDDEN="1")) as process:
        try:
            exercise(Probe(process))
        finally:
            process.stdin.close()
            try:
                process.wait(4)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(4)
        assert process.returncode == 0
    print("PASS · isolated panel closed")


if __name__ == "__main__":
    main()
