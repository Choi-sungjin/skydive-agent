"""Explicit real-window test for local video. Only run with a disposable Calculator session."""
import sys
from pathlib import Path
from threading import Event, Thread
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    if sys.argv[1:] != ["--live-calculator"] or not __debug__:
        raise SystemExit("Use --live-calculator to allow local Calculator capture and reset.")
    from skydive.video import observe
    from skydive.video_model import VideoModel
    import skydive.video as pipeline
    from skydive.engine import Engine
    from skydive.commands import Plan
    engine = Engine()
    assert engine.perform(Plan("calculator", "open"))["ok"]
    pipeline._model = VideoModel()
    stop = Event()
    history = []
    before = time.monotonic()

    def report(reply):
        history.append(reply)
        print("clip", reply["through_frame"], reply.get("readout"), reply["description"][:180], flush=True)
        if len(history) >= 3:
            stop.set()

    thread = Thread(target=observe, args=("calculator", "What changed on the calculator display?", stop, report))
    thread.start()
    try:
        result = engine.perform(Plan("calculator", "calculate", "128+37"), agent="Skydive")
        assert result["display"] == "165"
        thread.join(timeout=65)
        assert len(history) == 3
        assert all(h["frames"] == 12 and h["fps"] == 4 for h in history)
        assert all(a["through_frame"] < b["through_frame"] for a, b in zip(history, history[1:]))
        print("PASS · continuous window stream and Calculator · seconds", round(time.monotonic()-before, 1))
    finally:
        stop.set()
        thread.join(timeout=15)
        engine.close()


if __name__ == "__main__":
    main()
