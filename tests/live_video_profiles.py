"""Opt-in blind video test with synthetic media only, no desktop or microphone access."""
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def challenge():
    from PIL import Image, ImageDraw, ImageFont
    from skydive.direct import encode
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 230)
    values = []
    frames = bytearray()
    while len(values) < 3:
        n = str(secrets.randbelow(900) + 100)
        if n in values:
            continue
        values.append(n)
        frame = Image.new("RGB", (1024, 640), "#142439")
        ImageDraw.Draw(frame).text((512,320),n,font=font,fill="white",anchor="mm")
        frames.extend(frame.convert("RGBA").tobytes("raw", "BGRA") * 6)
    return encode(frames,1024,640,6), values


def run(profile):
    from skydive.acp import Session, HELIUM, NEON
    from skydive.drivers import command
    model = HELIUM if profile.startswith(HELIUM) else NEON
    argv,env = command(profile)
    media, expected = challenge()
    started = monotonic()
    with TemporaryDirectory() as tmp:
        s = Session(argv[3],tmp,env,model,Event())
        try:
            raw = s.ask("Read the three distinct 3-digit numbers in this video in chronological order. "
                        "Return only the numbers separated by commas. If you cannot see the video return MISSING.",
                        video=media)
            passed = raw.replace(" ", "").strip().split(",") == expected
            print(json.dumps(dict(profile=profile,model=model,settings=s.settings,verified=passed,
                             seconds=round(monotonic()-started,1),synthetic_codes=expected)),flush=True)
            return passed
        finally:
            s.close()


if __name__ == "__main__":
    if sys.argv[1:] != ["--live"]:
        raise SystemExit("Use --live to send only synthetic MP4s to both Gemini model families and profiles.")
    failures = []
    for name in ("gemini-first","gemini-second","gemini-helium-xhigh","gemini-helium-xhigh-2"):
        try:
            if run(name):
                continue
        except Exception as exc:
            print(name, type(exc).__name__,flush=True)
        failures.append(name)
    if failures:
        print("failed",failures)
        raise SystemExit(1)
