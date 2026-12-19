"""Mission video context. A single live, scoped stream follows the active task window."""
import json
import re
import subprocess

from . import video


def timeline(frames):
    try:
        raw = subprocess.run([video.STREAM.with_name("video-text")], input=frames.tobytes(),
                             timeout=10, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return json.loads(raw.stdout)["timeline"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise RuntimeError("video_text_unavailable") from None


def temporal_labels(rows):
    """Keep the times and labels, not an inferred answer. Never read page internals."""
    seen = []
    for row in rows:
        for text in row["lines"]:
            match = re.fullmatch(r"([AB])\s*([0-9]{2})", text, flags=re.I)
            if match:
                seen.append({"frame": row["frame"], "label": match[1].upper(), "digits": match[2]})
    return seen


class Vision:
    def __init__(self, stopped):
        self.stopped = stopped
        self.stream = None
        self.target = None
        self.clips = 0

    def close(self):
        if self.stream:
            self.stream.close()
        self.target = self.stream = None

    def observe(self, app, *, pid=None, document=None, exercise=False):
        """Take a fresh contiguous clip after each change, while ingest continues during decisions."""
        target = (app, pid, document)
        if self.target != target or self.stream.done.is_set():
            self.close()
            self.stream = video.WindowVideo(app, browser_pid=pid, document=document)
            self.stream.start(self.stopped)
            self.target = target
        stream = self.stream
        start = stream.count
        frames, end = stream.clip(start + video.FRAMES // 2, self.stopped)
        if self.stopped.is_set():
            raise RuntimeError("cancelled")
        rows = timeline(frames)
        if self.stopped.is_set():
            raise RuntimeError("cancelled")
        caption = video.describe(frames, "Briefly describe the visible activity during this video.")
        del frames
        self.clips += 1
        view = {"app":app, "fps":video.FPS, "first_frame":end - video.FRAMES + 1,
                "last_frame":end, "frames":video.FRAMES, "caption_estimate":caption[:350]}
        if exercise:
            # The agent must reconstruct the order using labelled readings, not a DOM value.
            view["sequence"] = temporal_labels(rows)
        else:
            # Pass only short extracts to the planner. Never return the underlying video.
            view["visible_text"] = list(dict.fromkeys(line for row in rows for line in row["lines"]))[:10]
        return view
