"""Opt-in response identity checks. Send only a public word, never a window or a draft."""
import argparse
import json
from pathlib import Path
import re
import sys
from threading import Event
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from skydive import drivers, frame_media  # noqa: E402
from skydive.decisions import Planner  # noqa: E402
from skydive.profiles import CATALOG, GEMINI  # noqa: E402


def probe(key):
    before = monotonic()
    stopped = Event()
    expected = CATALOG[key].model_id
    request = "Return only the single word SKY. No tools. Do not access files or the network."
    try:
        if key in GEMINI:
            with Planner(key, stopped) as planner:
                reply = planner.session.ask(request)
                model = planner.model
        else:
            reply, model = frame_media.ask(key, request, None, stopped)
        match = bool(model and drivers._model_id(model) and (not expected or expected == model))
        ok = match and reply.strip().strip('".').upper() == "SKY"
        row = dict(confirmed=match, model=model if match else "", ok=ok)
    except (RuntimeError, ValueError, OSError) as exc:
        error = str(exc)
        row = dict(ok=False, error=error if re.fullmatch(r"[a-z_]{1,53}", error) else type(exc).__name__)
    print(json.dumps(dict(profile=key, seconds=round(monotonic()-before, 2), **row)), flush=True)
    return row["ok"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=(*GEMINI, *frame_media.PROFILES), required=True, nargs="+")
    result = [probe(key) for key in parser.parse_args().live]
    raise SystemExit(not all(result))
