"""Opt-in temporal order check. No microphone or desktop access."""
import argparse
import json
from pathlib import Path
import re
import secrets
import sys
from threading import Event
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skydive import frame_media  # noqa: E402


def challenge():
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 180)
    values = secrets.SystemRandom().sample(range(100, 1000), 3)
    frames = []
    for code in values:
        frame = Image.new("RGB", (768, 480), "#142439")
        ImageDraw.Draw(frame).text((384, 240), str(code), font=font, fill="white", anchor="mm")
        frames.extend([np.asarray(frame)] * 2)
    return np.stack(frames), values


def run(profile, reverse):
    frames, codes = challenge()
    prompt = ("The sequence has three different three-digit numbers. Each stays visible for two frames. "
              "Return the three numbers in the order of appearance as a JSON array of integers. "
              "Do not use tools or include any other text.")
    schema = (dict(type="object", properties={"codes":dict(type="array", items={"type":"integer"},
                   minItems=3, maxItems=3)}, required=["codes"], additionalProperties=False)
              if profile == frame_media.LOCAL else None)
    if schema:
        prompt += ' Wrap the array in a JSON object using key "codes".'
    model = None
    passed = True
    for backwards in ([False, True] if reverse else [False]):
        start = monotonic()
        pixels = frames[::-1].copy() if backwards else frames
        expected = codes[::-1] if backwards else codes
        raw, actual = frame_media.ask(profile, prompt, pixels, Event(), schema=schema)
        try:
            reply = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip()))
        except ValueError:
            reply = None
        if isinstance(reply, dict):
            reply = reply.get("codes")
        correct = reply == expected and bool(actual) and (not model or model == actual)
        print(json.dumps(dict(profile=profile, model=actual, reversed=backwards, verified=correct,
                              seconds=round(monotonic()-start,1), synthetic_codes=expected)), flush=True)
        model = actual
        passed &= correct
    return passed


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", nargs="+", choices=frame_media.PROFILES, required=True)
    p.add_argument("--reverse", action="store_true")
    args = p.parse_args()
    failed = []
    for profile in args.live:
        try:
            if run(profile, args.reverse):
                continue
        except Exception as exc:
            print(profile, type(exc).__name__, flush=True)
        failed.append(profile)
    print("failed", failed)
    raise SystemExit(bool(failed))
