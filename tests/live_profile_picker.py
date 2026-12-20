"""Drive the actual AppKit chooser via Accessibility on its own PID, without starting any jobs."""
from pathlib import Path
import os
import subprocess
import sys

from live_bar import PANEL, Probe, attribute, walk, wait_for

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skydive.vibe import CHOICES  # noqa: E402

PICKER = "에이전트 · 모델 · 계정 선택"
DRAFT = "이 초안은 전송하지 마세요"


def buttons(bar):
    return [x for w in bar.windows() for x in walk(w) if attribute(x, "AXRole") == "AXButton"]


def label(node):
    return attribute(node, "AXDescription") or attribute(node, "AXHelp")


def find(bar, name):
    def lookup():
        candidates = [x for x in buttons(bar) if label(x) == name]
        assert len(candidates) <= 1, name
        return candidates[0] if candidates else None
    return wait_for(lookup, name)


def choose(bar, name):
    bar.press(find(bar, name))


def visible_choice(bar, name):
    return wait_for(lambda: attribute(find(bar, PICKER), "AXValue") == name, name)


def send_state(bar, selected, *, automatic=False):
    bar.post("state", choices=CHOICES, model=selected, status="입력 대기", answer="",
             automatic=automatic, automaticAvailable=True, armed=True, busy=False,
             live=False, running=False, listening=False, voice="기기", pending=0)


def exercise(bar):
    current = "local"
    send_state(bar, current)
    bar.post("show")
    bar.post("draft", text=DRAFT)
    choose(bar, PICKER)
    labels = list(map(label, buttons(bar)))
    assert labels.count("에이전트 Gemini") == 1
    assert sum(s.startswith("에이전트 ") and s != PICKER for s in labels if s) == len({p["agent"] for p in CHOICES})
    choose(bar, "에이전트 Gemini")
    choose(bar, "모델 Neon High")
    choose(bar, "계정 2")
    choose(bar, "선택 취소  Esc")
    bar.idle()
    bar.draft(DRAFT)
    visible_choice(bar, CHOICES[0]["name"])
    for row in [*CHOICES[1:], CHOICES[0]]:
        choose(bar, PICKER)
        choose(bar, "에이전트 " + row["agent"])
        for field, prefix in (("model", "모델 "), ("account", "계정 ")):
            text = row[field]
            node = find(bar, text if text.startswith(prefix) else prefix + text)
            if attribute(node, "AXEnabled"):
                bar.press(node)
        choose(bar, "선택 적용")
        bar.expect("select", model=row["id"])
        send_state(bar, row["id"])
        visible_choice(bar, row["name"])
        bar.draft(DRAFT)
        print("PASS", row["id"], flush=True)
    send_state(bar, "gemini-helium-xhigh-2", automatic=True)
    choose(bar, PICKER)
    choose(bar, "모델 Neon High")
    choose(bar, "선택 적용")
    bar.expect("select", model="gemini-second")
    send_state(bar, "gemini-second")
    bar.idle()
    bar.draft(DRAFT)
    bar.post("hide")
    bar.expect("hide")
    wait_for(lambda: not bar.windows(), "panel hidden")


def main():
    with subprocess.Popen([PANEL], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                          env=dict(HOME=os.environ["HOME"], PATH="/usr/bin:/bin",
                                   SKYDIVE_START_HIDDEN="1")) as panel:
        try:
            exercise(Probe(panel))
        finally:
            panel.stdin.close()
            try:
                panel.wait(5)
            except subprocess.TimeoutExpired:
                panel.terminate()
                panel.wait(4)
        assert panel.returncode == 0
    print("PASS cancel, preserve account, draft, close")


if __name__ == "__main__":
    main()
