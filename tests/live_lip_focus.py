"""Opt-in tracking test using two previously acquired silent public clips.

Use a GRID 360x288 frontal-word take and the 1080x606 Wikitongues
exchange excerpt. Creates only temporary silent composites. No camera,
network, model inference or personal recordings.
"""
import argparse
import base64
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np


def make(destination, a, b, graph):
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-filter_complex_threads", "1",
        "-i", str(a), "-i", str(b), "-filter_complex", graph, "-map", "[output]",
        "-an", "-map_metadata", "-1", "-c:v", "libx264", "-preset", "ultrafast",
        "-threads", "1", "-crf", "10", "-pix_fmt", "yuv420p", "-frames:v", "21",
        str(destination)], check=True, timeout=15)


def read(helper, video):
    data = subprocess.run(
        [str(helper), "--video", str(video), "--rgb"], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=25
    ).stdout
    packets = [json.loads(row) for row in data.splitlines()]
    assert packets[0] == {"event": "ready", "ok": True}
    for row in packets:
        if row["event"] != "frame":
            assert not {"outer", "inner", "rgb"}.intersection(row)
    return packets


def frames(rows):
    return [row for row in rows if row["event"] == "frame"]


def compare(a, b):
    def pixels(row):
        decoded = base64.b64decode(row["rgb"], validate=True)
        assert len(decoded) == 224 * 224 * 3
        return np.frombuffer(decoded, np.uint8).astype(np.float32)
    return float(np.abs(pixels(a) - pixels(b)).mean())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--helper", type=Path, required=True)
    parser.add_argument("--grid", type=Path, required=True)
    parser.add_argument("--exchange", type=Path, required=True)
    args = parser.parse_args()
    helper = args.helper.resolve(strict=True)
    a, b = (v.resolve(strict=True) for v in (args.grid, args.exchange))
    with TemporaryDirectory() as work:
        def clip(key, graph):
            dest = Path(work) / (key + ".mp4")
            make(dest, a, b, graph)
            rows = read(helper, dest)
            print(key, "frames", len(frames(rows)), "terminal",
                  rows[-1].get("error",rows[-1]["event"]),flush=True)
            return rows

        # Two equal size mirrored faces, neither clearly closer to center.
        twin = ("color=black:s=1080x288:r=25:d=1[base];[0:v]split=2[one][other];"
                "[other]hflip[two];")
        ambiguous = clip("tie", twin +
            "[base][one]overlay=112:0[m];[m][two]overlay=608:0[output]")
        assert not frames(ambiguous) and ambiguous[-1].get("error") == "multiple_faces"
        assert any(r.get("reason") == "multiple_faces" for r in ambiguous)
        settle = clip("settle", twin +
            "[base][one]overlay=x='if(lt(n,11),112,380)':y=0[m];"
            "[m][two]overlay=608:0:enable='lt(n,10)'[output]")
        assert 0 < len(frames(settle)) < 21 and frames(settle)[0]["t"] >= .36
        assert settle[-1]["event"] == "end"

        pair = ("color=black:s=1080x288:r=25:d=1[base];"
                "[1:v]crop=360:288:250:190[guest];")
        lose = clip("loss", pair +
            "[base][0:v]overlay=380:0:enable='lt(n,10)'[m];[m][guest]overlay=720:0[output]")
        assert lose[-1].get("error") == "face_changed" and frames(lose)
        assert max(r["t"] for r in frames(lose)) < .41

        # Both move left. The guest eventually occupies a position closer
        # to center than the original owner, but only the owner may be read.
        owner_only = clip("owner", "color=black:s=1080x288:r=25:d=1[base];"
            "[base][0:v]overlay=x='380-12*n':y=0[output]")
        guest_only = clip("guest", pair + "[base][guest]overlay=360:0[output]")
        mixed = clip("arrival", pair +
            "[base][0:v]overlay=x='380-12*n':y=0[m];"
            "[m][guest]overlay=x='736-12*n':y=0:enable='gte(n,5)'[output]")
        assert all(rows[-1]["event"]=="end" for rows in (owner_only,guest_only,mixed))
        single = {r["t"]:r for r in frames(owner_only)}
        bystander = {r["t"]:r for r in frames(guest_only)}
        latter = [r for r in frames(mixed) if r['t'] >= .6]
        assert len(frames(mixed)) == 21 and len(latter) >= 5
        for record in latter:
            t = record["t"]
            assert compare(record,single[t]) < compare(record,bystander[t]), "silent switch"
        print("PASS ambiguous wait, clear acquisition, lost owner, crossing midpoint, one crop per input")


if __name__ == "__main__":
    main()
