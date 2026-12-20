"""Speaker-specific silent word templates. Only relative motion survives an explicit save."""
from dataclasses import dataclass, field
from itertools import combinations
from statistics import median
import json
import math
import os
from pathlib import Path
import stat
import tempfile

import numpy as np

from .commands import valid_prose
from .hangul import compose
from .ipc import _unique_object

MAX_SECONDS = 8
MAX_LABELS = 48
EXAMPLES = 5
STEPS = 32
DIMS = 9
MAX_FILE = 1024 * 1024
MAX_GAP = .32
MOTION_FRAMES = 4


@dataclass(frozen=True)
class Frame:
    t: float
    features: tuple
    outline: tuple = field(default=(), repr=False)
    rgb: bytes = field(default=b"", repr=False)


def _number(n):
    return type(n) in (float, int) and math.isfinite(n)


def frame(packet, pixels=b""):
    """Measure the two lip contours in head-aligned units of inter-eye distance."""
    t, q = packet.get("t"), packet.get("quality")
    if not _number(t) or not 0 <= t <= 31 or not _number(q) or not .19 < q <= 1:
        raise ValueError("invalid_landmarks")
    rings = []
    for k in ("outer", "inner"):
        v = packet.get(k)
        if type(v) is not list or len(v) != 12 or not all(
            type(p) is list and len(p) == 2 and all(_number(x) and abs(x) <= 1 for x in p)
            for p in v
        ):
            raise ValueError("invalid_landmarks")
        rings.append(np.asarray(v, dtype=np.float64))
    outer, inner = rings
    width = outer[6, 0] - outer[0, 0]
    inner_width = inner[6, 0] - inner[0, 0]
    if not .23 < width < 1.5 or not 0 <= inner_width <= 1.16 * width:
        raise ValueError("invalid_landmarks")
    upper, lower = outer[1:6, 1], outer[11:6:-1, 1]
    opening = inner[11:6:-1, 1] - inner[1:6, 1]
    height = lower - upper
    data = (opening[2], np.mean(opening), height[2], width, inner_width,
            np.mean(lower), np.mean(upper), np.mean(height[[0, 4]]), opening[2] / width)
    outline = tuple(np.round(np.concatenate(rings)[:, 1], 3).tolist())
    return Frame(t, tuple(float(x) for x in data), outline, pixels)


def motion(rows):
    """Robust excursion; static lips and single-frame glitches should not start a draft."""
    if len(rows) < MOTION_FRAMES:
        return 0.
    values = np.sort([r.features[:4] for r in rows], axis=0)
    # The smallest range left after removing any one frame. A single
    # landmark jump cannot count as two adjacent moving averages.
    span = np.minimum(values[-1] - values[1], values[-2] - values[0])
    return max(span[0], span[1], span[2], span[3] * .64)


class Utterance:
    """Short push-to-read session with quiet lead-in, automatic endpoint and manual finish."""
    def __init__(self):
        self.rows = []
        self.started = self.last_motion = None
        self.last_t = -1.
        self.hint = "no_face"

    def _advance(self, t):
        if not _number(t) or not self.last_t < t <= 31:
            raise ValueError("invalid_timing")
        self.last_t = t
        if self.rows and t - self.rows[-1].t > MAX_GAP:
            if self.started is not None:
                raise ValueError("face_lost")
            self.rows.clear()

    def gap(self, t, reason):
        self._advance(t)
        self.hint = reason

    def add(self, point):
        self._advance(point.t)
        if len(self.rows) >= 540:
            raise ValueError("invalid_timing")
        self.rows.append(point)
        if self.started is None:
            # A busy camera can deliver fewer than four samples per window.
            # Preserve the minimum needed by motion(), still enforcing MAX_GAP.
            while len(self.rows) > MOTION_FRAMES and point.t - self.rows[0].t > .48:
                self.rows.pop(0)
            if motion(self.rows) < .047:
                return False
            self.started = self.last_motion = point.t
        recent = [r for r in self.rows[-16:] if point.t - r.t <= .28]
        if len(recent) < MOTION_FRAMES:
            recent = self.rows[-MOTION_FRAMES:]
        if motion(recent) > .032:
            self.last_motion = point.t
        return (point.t - self.last_motion >= .82 or
                point.t - self.rows[0].t >= MAX_SECONDS - .04)

    def finish(self):
        if not self.rows:
            raise ValueError(self.hint)
        if self.started is None:
            raise ValueError("no_motion")
        rows = [r for r in self.rows if r.t <= self.last_motion + .18]
        return validate(rows)


def validate(rows):
    if len(rows) < 6 or len(rows) > 540 or rows[-1].t - rows[0].t < .2:
        raise ValueError("too_short")
    if rows[-1].t - rows[0].t > MAX_SECONDS + MAX_GAP:
        raise ValueError("too_long")
    if any(not 0 < b.t - a.t <= MAX_GAP for a, b in zip(rows, rows[1:])):
        raise ValueError("face_lost")
    if motion(rows) < .047:
        raise ValueError("no_motion")
    return rows


def signature(rows):
    """Remove geometry offsets, resample in time and quantize. No image or absolute position."""
    validate(rows)
    times = np.asarray([r.t for r in rows])
    values = np.asarray([r.features for r in rows])
    if values.shape != (len(rows), DIMS) or not np.isfinite(values).all():
        raise ValueError("invalid_landmarks")
    # Exclude variable waiting time before and after the word. Keep a
    # short margin so initial and final lip closures remain observable.
    key = values[:, :4] * [1., .9, .8, .66]
    onset = np.flatnonzero(np.max(np.abs(key - key[0]), axis=1) > .025)
    offset = np.flatnonzero(np.max(np.abs(key - key[-1]), axis=1) > .025)
    if len(onset) and len(offset):
        lo = np.searchsorted(times, times[onset[0]] - .04000001)
        hi = np.searchsorted(times, times[offset[-1]] + .04000001)
        if hi - lo >= 6 and times[hi-1] - times[lo] >= .25 and motion(rows[lo:hi]) >= .047:
            times, values = times[lo:hi], values[lo:hi]
    grid = np.linspace(times[0], times[-1], STEPS)
    x = np.column_stack([np.interp(grid, times, col) for col in values.T])
    # Keep the magnitude of closures while removing static anatomical shape.
    x -= x.mean(axis=0)
    weights = np.array([1., .8, .85, .65, .22, .55, .4, .45, .6])
    x = (x / np.maximum(x.std(axis=0), .033)) * weights
    return np.rint(x * 24).clip(-127, 127).astype(np.int8).tolist()


def distance(a, b, *, channels=None, margin=0):
    """Constrained dynamic time warping, penalizing differences in motion and speed."""
    x, y = np.asarray(a, dtype=float) / 24, np.asarray(b, dtype=float) / 24
    if channels is not None:
        x, y = x[:, channels], y[:, channels]
    if margin:
        x, y = x[margin:-margin], y[margin:-margin]
    count = len(x)
    differences = x[:, None] - y[None, :]
    speed = np.gradient(x, axis=0)[:, None] - np.gradient(y, axis=0)[None, :]
    cost = np.sqrt(np.mean(differences**2 + .45 * speed**2, axis=-1)).tolist()
    prev = [0.] + [math.inf] * count
    for i, row in enumerate(cost, 1):
        now = [math.inf] * (count + 1)
        for j in range(max(1, i - 7), min(count, i + 7) + 1):
            now[j] = row[j-1] + min(prev[j-1], prev[j] + .025, now[j-1] + .025)
        prev = now
    return prev[-1] / count


def _settings(samples):
    """Choose a speaker's useful channels without seeing the current query.

    Conservative full-contour fallback for scarce, unbalanced or large books.
    Never let a test take teach its own label. Selection is by leave-one-out
    accuracy and margin on the stored templates only.
    """
    labels = [k for k, values in samples.items() if len(values) >= 3]
    default = (None, 0, .25)
    if not 2 <= len(labels) <= 6 or len(labels) != len(samples):
        return default
    refs = [(k, row) for k in labels for row in samples[k]]
    best = None
    for channels, margin in ((None, 0), ((3, 4), 0), ((0, 3, 5, 6), 3), ((2, 3, 6, 7), 0)):
        # Pairwise comparisons are symmetric and shared by both voting rules.
        matrix = np.zeros((len(refs), len(refs)))
        for i, j in combinations(range(len(refs)), 2):
            matrix[i,j] = matrix[j,i] = distance(refs[i][1],refs[j][1],channels=channels,margin=margin)
        for blend in (.25, 0.):
            hits = []
            for i, (name, _) in enumerate(refs):
                votes = {}
                for k in labels:
                    costs = sorted(matrix[i,j] for j, (key, _) in enumerate(refs) if j != i and key == k)
                    votes[k] = (1-blend)*costs[0] + blend*costs[1]
                other = min(value for k, value in votes.items() if k != name)
                hits.append((other-votes[name]) / (other+votes[name]+.001))
            score = (sum(g > 0 for g in hits), float(np.mean(hits)))
            if best is None:
                best = score
                baseline = score[0]
                chosen = default
            elif score > best and score[0] >= baseline + 2:
                best = score
                chosen = channels,margin,blend
    return chosen


def rank(query, vocabulary):
    """Return up to three plausible labels; distances are not probabilities."""
    channels, margin, blend = _settings(vocabulary)
    scored = []
    for name, examples in vocabulary.items():
        # A subspace selected for separating known phrases cannot authorize
        # an otherwise dissimilar motion. Keep a full-contour rejection gate.
        costs = sorted(distance(query, example) for example in examples)
        score = .75 * costs[0] + .25 * costs[min(1, len(costs)-1)]
        radius = .45
        if len(examples) >= 3:
            spread = median(distance(a, b) for a, b in combinations(examples, 2))
            radius = min(.5, max(.38, 1.3 * spread))
        if score > radius:
            continue
        if channels:
            costs = sorted(distance(query, ex, channels=channels, margin=margin) for ex in examples)
        vote = (1-blend)*costs[0] + blend*costs[min(1,len(costs)-1)]
        scored.append((vote, name))
    scored.sort()
    return [(name, score) for score, name in scored[:3]]


def label(text):
    if type(text) is not str or not text.isprintable():
        raise ValueError("invalid_label")
    word = compose(" ".join(text.split()))
    if not valid_prose(word, 64):
        raise ValueError("invalid_label")
    return word


def _check_sample(rows):
    return type(rows) is list and len(rows) == STEPS and all(
        type(row) is list and len(row) == DIMS and all(type(x) is int and -127 <= x <= 127 for x in row)
        for row in rows
    )


class Lexicon:
    """A bounded, local-only vocabulary with owner-only permissions and atomic replacement."""
    def __init__(self, root=None):
        self.root = root or Path.home() / ".local/share/skydive-agent/lips"
        self.path = self.root / "words-v1.json"

    def _directory(self, create):
        if create:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe_vocabulary")

    def load(self):
        try:
            self._directory(False)
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                    or info.st_size > MAX_FILE or info.st_nlink != 1):
                raise ValueError("unsafe_vocabulary")
            words = json.loads(source.read(MAX_FILE + 1), object_pairs_hook=_unique_object)
        if type(words) is not dict or len(words) > MAX_LABELS:
            raise ValueError("invalid_vocabulary")
        for key, items in words.items():
            if (label(key) != key or type(items) is not list or not 1 <= len(items) <= EXAMPLES
                    or not all(_check_sample(item) for item in items)):
                raise ValueError("invalid_vocabulary")
        return words

    def update(self, name, sample):
        name = label(name)
        words = self.load()
        if sample is None:
            if name not in words:
                raise ValueError("unknown_label")
            del words[name]
        else:
            if not _check_sample(sample):
                raise ValueError("invalid_sample")
            if name not in words and len(words) >= MAX_LABELS:
                raise ValueError("vocabulary_full")
            words[name] = (words.get(name, []) + [sample])[-EXAMPLES:]
        self._directory(True)
        raw = json.dumps(words, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > MAX_FILE:
            raise ValueError("vocabulary_full")
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as tmp:
            path = Path(tmp.name)
            try:
                tmp.write(raw)
                tmp.flush()
                os.replace(path, self.path)
            finally:
                path.unlink(missing_ok=True)
        return words
