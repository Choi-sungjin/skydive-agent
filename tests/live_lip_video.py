"""Opt-in, silent video fixtures for the native landmark and Korean model path."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skydive.lip_capture import Take, video_bytes  # noqa: E402
from skydive.lipreading import Lexicon, rank, signature  # noqa: E402


def grid(manifest):
    """Check separate takes. Labels are never included in the feature extraction."""
    data = json.loads(manifest.read_text())
    assert len({r["source_id"] for r in data}) == len(data)
    with TemporaryDirectory() as temp:
        book = Lexicon(Path(temp)/"book")
        tests = []
        for row in data:
            path = (manifest.parent/row["path"]).resolve(strict=True)
            assert path.is_relative_to(manifest.parent.resolve())
            take = Take(lambda *_: None)
            series = take.collect(False, test_video=path)
            assert take.process is None
            if row["split"] == "train":
                book.update(row["label"], signature(series))
            else:
                assert row["split"] == "test"
                tests.append((row["label"], signature(series)))
        trained = book.load()
        results = [rank(sample, trained) for _, sample in tests]
        correct = sum(bool(out) and name == out[0][0] for (name, _), out in zip(tests, results))
        print(json.dumps(dict(classes=len(trained), held_out=len(tests), correct=correct)), flush=True)
        return len(trained) >= 2 and len(tests) > 0 and correct == len(tests)


def korean(path):
    take = Take(lambda *_: None)
    start = monotonic()
    clip = take.collect(True, test_video=path.resolve(strict=True))
    assert take.process is None
    t = monotonic()
    results = take.predict(video_bytes(clip))
    assert take.process is None
    print(json.dumps(dict(frames=len(clip), capture_seconds=round(t-start,2),
                          inference_seconds=round(monotonic()-t,2), suggestions=results),ensure_ascii=False))
    return bool(results)


def korean_stream(path):
    """Check in-flight Hangul revisions and cleanup using a public local video only."""
    from skydive.lip_stream import LiveTake

    if (path.is_symlink() or not path.is_file() or path.suffix.lower() not in (".mp4", ".mov", ".m4v")
            or not 0 < path.stat().st_size <= 536_870_912):
        raise SystemExit("Provide a local public MP4, MOV or M4V fixture.")

    events = []

    def has_hangul(text):
        return isinstance(text, str) and any("가" <= char <= "힣" for char in text)

    def record(kind, value):
        # Keep only times and counts. Never record the video, its path, or recognized text.
        if kind == "partial":
            events.append((kind, monotonic(), int(has_hangul(value))))
        elif kind == "result":
            count = len(value) if isinstance(value, list) and all(map(has_hangul, value)) else 0
            events.append((kind, monotonic(), count))
        elif kind in ("align", "stream_end", "error"):
            events.append((kind, monotonic(), 0))

    take = LiveTake(record, test_video=path.resolve(strict=True))
    start = monotonic()
    try:
        take.start()
        completed = take.closed.wait(100)
    finally:
        take.stop()
        take.closed.wait(5)
    assert completed and take.closed.is_set(), "stream timeout"
    assert take.process is None and take.camera.process is None, "worker still active"
    assert not any(kind == "error" for kind, _, _ in events), "stream failed"
    ready = [t for kind, t, _ in events if kind == "align"]
    ended = [t for kind, t, _ in events if kind == "stream_end"]
    results = [(t, n) for kind, t, n in events if kind == "result"]
    assert ready and len(ended) == len(results) == 1, "missing or duplicate stream boundary"
    final, count = results[0]
    assert ready[0] < ended[0] <= final and count > 0, "no final Korean candidates"
    updates = [t for kind, t, n in events if kind == "partial" and n and ready[0] <= t < ended[0]]
    assert updates, "no Hangul partial while capture was active"
    print(json.dumps(dict(partials=len(updates), candidates=count,
                          ready_seconds=round(ready[0]-start, 3),
                          first_partial_seconds=round(updates[0]-ready[0], 3),
                          capture_seconds=round(ended[0]-ready[0], 3),
                          final_seconds=round(final-start, 3))), flush=True)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    data = parser.add_mutually_exclusive_group(required=True)
    data.add_argument("--grid-manifest", type=Path)
    data.add_argument("--public-korean-video", type=Path)
    data.add_argument("--public-korean-stream", type=Path)
    args = parser.parse_args()
    if args.public_korean_stream:
        ok = korean_stream(args.public_korean_stream)
    elif args.grid_manifest:
        ok = grid(args.grid_manifest)
    else:
        ok = korean(args.public_korean_video)
    raise SystemExit(not ok)
