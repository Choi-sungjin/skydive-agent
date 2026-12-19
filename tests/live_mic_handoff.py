"""Opt-in acoustic handoff check. No inference provider, on-disk audio capture or transcript logging."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Event
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from skydive.listening import Listener  # noqa: E402
from skydive.steering import Steering  # noqa: E402


def public_clip(arg):
    path=Path(arg).resolve(strict=True)
    if not path.is_file() or path.suffix.lower()!=".wav" or path.stat().st_size>2_000_000:
        raise argparse.ArgumentTypeError("Use a short public WAV pronunciation.")
    return path


def play(path):
    return subprocess.Popen(["/usr/bin/afplay",str(path)],stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def match(text, expected):
    return re.sub(r"[\s,.?!。]+","",text)==expected


def trial(first, second):
    ready, initial, revised, fail = Event(),Event(),Event(),Event()
    control=Steering(Event())
    times={}
    events=[]
    def draft(kind,text):
        if kind=="ready":
            ready.set()
        elif kind=="text":
            if match(text,"안녕하세요") and listener.hold():
                initial.set()
            else:
                fail.set()
        elif kind=="error":
            fail.set()

    def live(kind,text):
        # Stop measuring at the accepted follow-up. A later room sound must
        # not replace the onset of the utterance that was just recognized.
        events.append(kind)
        if kind=="no_speech":
            control.silence()
            if not control.pending and not revised.is_set():
                times.pop("onset",None)
            return
        if revised.is_set():
            return
        if kind=="speech_start":
            control.speaking()
            times.setdefault("onset",monotonic())
        elif kind=="text":
            if "onset" in times and match(text,"내리다") and control.submit(text,voice=True)=="accepted":
                times["heard"]=monotonic()
                revised.set()
            else:
                fail.set()
        elif kind=="error":
            fail.set()

    listener=Listener(draft)
    same=held=interrupted=False
    try:
        listener.start()
        if ready.wait(20) and not fail.is_set():
            children=tuple(listener._children)
            with play(first) as playback:
                playback.wait(8)
            if initial.wait(8) and not fail.is_set():
                token=control.begin(monotonic()+5)
                with play(second) as playback:
                    # Begin a real utterance while ownership is changing, as can
                    # happen if GUI approval and foreground validation take time.
                    sleep(.8)
                    held=listener.handoff(live)
                    playback.wait(8)
                if revised.wait(8):
                    same=bool(len(children)==2 and tuple(listener._children)==children
                              and all(proc.poll() is None for proc in children))
                    interrupted=not control.commit(token) and control.interruptions==1
                    until=monotonic()+3
                    while control.pending and monotonic()<until:
                        sleep(.04)
    finally:
        listener.stop()
        listener.closed.wait(5)
        control.finish()
    result=dict(source="physical_mic", first_match=initial.is_set(), followup_match=revised.is_set(),
                same_mic_and_recognizer=same, handoff=held, cancelled_old_decision=interrupted,
                closed=listener.closed.is_set(), released=not control.pending)
    result["ok"]=bool(all(result.values()) and not fail.is_set() and control.received==1 and control.pending==0)
    result["events"]=events
    if "heard" in times:
        result["heard_after_handoff_ms"]=round(1000*(times["heard"]-times["onset"]))
    print(json.dumps(result),flush=True)
    return result["ok"]


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--microphone",action="store_true",required=True)
    parser.add_argument("--hello",type=public_clip,required=True)
    parser.add_argument("--lower",type=public_clip,required=True)
    args=parser.parse_args()
    raise SystemExit(not trial(args.hello,args.lower))
