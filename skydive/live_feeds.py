"""Time-aligned live feeds from the operator's application instances only.

No desktop capture, files or screenshots. The composite is an in-memory video
transport, never an input surface or a substitute simulator.
"""

from contextlib import ExitStack
from dataclasses import dataclass, field
from threading import Event, RLock, Thread, current_thread
from time import monotonic, sleep

from .video import WindowVideo, _recent
from . import rolling

MAX_VIEWS = 4
FPS = 6
# Ten full-resolution 2x2 RGB tiles require 24,883,200 bytes. Reserve the
# final two or more frames of every dispatch for the current live suffix.
HISTORY_LIMIT = 10
HISTORY_SECONDS = 18


@dataclass(frozen=True)
class _Point:
    sampled: float
    numbers: dict
    observed: dict
    rgb: bytes = field(repr=False)


@dataclass
class _Interval:
    """One provider request. No retained BGRA packets or encoded files."""

    token: object = field(repr=False)
    scope: tuple
    through: float
    history: list = field(default_factory=list)

    def matches(self, token):
        # Steering creates a fresh Turn for each step even without new speech.
        return not self.token.is_set() and (
            self.token is token
            or (
                hasattr(token, "generation")
                and token.generation == getattr(self.token, "generation", None)
                and token.revision == getattr(self.token, "revision", None)
            )
        )

    def append(self, frame, limit):
        self.history.append(frame)
        if len(self.history) > min(limit, HISTORY_LIMIT):
            # Thin dense regions first. Preserve both ends on long model calls.
            points = self.history
            del points[
                min(range(1, len(points) - 1), key=lambda i: points[i + 1].sampled - points[i - 1].sampled)
            ]

    def before(self, selected, slots):
        if slots <= 0:
            return []
        end = min(p[-1].sampled for p in selected.values())
        eligible = [
            point
            for point in self.history
            if end - point.sampled <= HISTORY_SECONDS
            and all(
                point.numbers[key] < pair[0].number and point.observed[key] < pair[0].observed
                for key, pair in selected.items()
            )
        ]
        if len(eligible) <= slots:
            return eligible
        return [eligible[i * len(eligible) // slots] for i in range(slots)]


class LiveFeeds:
    def __init__(self, stopped, preview=None):
        self.stopped = stopped
        self.preview = preview
        self._preview_scope = ()
        self._subscriber_stop = Event()
        self._previewer = None
        self._timeline_limit = 0
        self._collector = None
        self._interval = None
        self._timeline_error = None
        self.sources = {}
        self.compact = False
        self.detail_key = None
        self.last = {}
        self._grid = {}
        self.since = 0.0
        self.lock = RLock()
        self.closed = False
        self.stack = ExitStack()
        self.delivered = 0
        self.feed_updates = 0
        self.started = 0.0

    def attach(self, key, **selector):
        with self.lock:
            if self.closed or self.stopped.is_set():
                raise ValueError("cancelled")
            if len(self.sources) >= MAX_VIEWS or key in self.sources:
                raise ValueError("invalid_feed")
            # The base SDV1 capture profile also supports 6 Hz timestamps.
            # Downsize on the window server for tightly constrained local GPUs.
            detail = self.detail_key == key
            stream = WindowVideo(key, sequence=detail or not self.compact, realtime=True, **selector)
            stream.detail = detail
            self.stack.callback(stream.close)
            stream.start(self.stopped)
            if self._interval is not None:
                self.mark()
            self.last[key] = 0
            self.sources[key] = stream
            if not self.started:
                self.started = monotonic()

    def mark(self):
        with self.lock:
            self.since = monotonic()
            self._grid.clear()
            self._interval = None

    def enable_timeline(self, max_frames):
        """Collect only between dispatches in an explicitly continuous session."""
        if type(max_frames) is not int or not 3 <= max_frames <= HISTORY_LIMIT + 2:
            raise ValueError("invalid_frames")
        with self.lock:
            if self.closed or self.stopped.is_set():
                raise ValueError("cancelled")
            if self._timeline_limit != max_frames:
                self._interval = None
                self._timeline_limit = max_frames
            if self._collector is None:
                self._collector = Thread(target=self._collect_loop, name="Skydive timeline", daemon=True)
                self._collector.start()

    def _check_interval(self, token):
        if self._timeline_error:
            raise ValueError(self._timeline_error)
        current = self._interval
        if current is None:
            return
        if current.scope != tuple(self.sources.items()):
            self._interval = None
            self._timeline_error = "selected_window_changed"
            raise ValueError(self._timeline_error)
        if not current.matches(token):
            self.mark()

    def _collect(self):
        with self.lock:
            current = self._interval
            if current is None:
                return
            self._check_interval(current.token)
            if self._interval is not current:
                return
            now = monotonic()
            while current.history and now - current.history[0].sampled > HISTORY_SECONDS:
                current.history.pop(0)
            selected = self._batch(2)
            if not selected:
                return
            latest = {k: pair[-1] for k, pair in selected.items()}
            observed = {k: sample.observed for k, sample in latest.items()}
            if min(observed.values()) <= current.through or now - min(observed.values()) > 0.5:
                return
            if current.history and any(
                stamp <= current.history[-1].observed[k] for k, stamp in observed.items()
            ):
                return
        # Tile once per observation, off the capture and inference threads.
        rgb = self._tile(latest, dict(current.scope)).tobytes()
        with self.lock:
            if self._interval is not current or self.closed or self.stopped.is_set():
                return
            self._check_interval(current.token)
            if self._interval is not current or monotonic() - min(observed.values()) > 0.5:
                return
            if any(stream.done.is_set() for stream in self.sources.values()):
                raise ValueError("window_unavailable")
            current.append(
                _Point(
                    min(s.sampled for s in latest.values()),
                    {k: s.number for k, s in latest.items()},
                    observed,
                    rgb,
                ),
                self._timeline_limit,
            )

    def _collect_loop(self):
        try:
            while not self._subscriber_stop.wait(0.25) and not self.stopped.is_set():
                self._collect()
        except Exception:
            with self.lock:
                if not self._timeline_error:
                    self._timeline_error = (
                        "window_unavailable"
                        if any(s.done.is_set() for s in self.sources.values())
                        else "video_timeline_unavailable"
                    )
        finally:
            with self.lock:
                self._interval = None

    def _batch(self, count, *, preview=False):
        # Align by Mach sample time, not by unrelated app-specific frame counters.
        now = monotonic()
        recent = {}
        for key, stream in self.sources.items():
            with stream.changed:
                if stream.done.is_set():
                    raise ValueError(stream.error or "window_unavailable")
                after = 0 if preview else self.last[key]
                recent[key] = _recent(stream.samples, after, self.since, FPS, now)
        if not recent:
            raise ValueError("missing_window")
        # A slow feed must not mask a later source that already lost its window.
        if any(len(items) < count for items in recent.values()):
            return None
        limit = min(items[-1].sampled for items in recent.values())
        selected = {}
        for key, items in recent.items():
            available = [v for v in items if v.sampled <= limit + 0.12]
            if len(available) < count:
                return None
            packet = available[-count:]
            if (
                packet[0].observed == packet[-1].observed
                or packet[0].sampled <= self.since
                or now - packet[-1].sampled > 0.5
                or now < packet[-1].sampled
            ):
                return None
            selected[key] = packet
        if any(
            max(p[i].sampled for p in selected.values()) - min(p[i].sampled for p in selected.values())
            > 0.27
            for i in range(count)
        ):
            return None
        return selected

    @staticmethod
    def _tile(group, streams, divisor=1, *, focus=None):
        from PIL import Image

        n = len(group)
        emphasized = [k for k in group if getattr(streams[k], "detail", False) is True]
        if focus is not None:
            emphasized = [focus]
        if n > 1 and len(emphasized) == 1:
            # Preserve all live views, with more pixels for the panel the
            # owner wants to read. This selection never depends on OCR.
            key = emphasized[0]
            # Preserve a full 768 by 480 view for reading when all
            # sources support it, without upscaling low-resolution inputs.
            full = all(stream.sequence for stream in streams.values())
            w, h = (256, 160) if full else (192, 120)
            w, h = w // divisor, h // divisor
            image = Image.new("RGB", (4 * w, 3 * h), (19, 24, 29))
            others = [k for k in group if k != key]
            for k, sample in group.items():
                stream = streams[k]
                source = Image.frombytes("RGB", (stream.width, stream.height), sample.pixels, "raw", "BGRX")
                size = (3 * w, 3 * h) if k == key else (w, h)
                offset = (0, 0) if k == key else (3 * w, h * others.index(k))
                image.paste(source.resize(size, Image.Resampling.BILINEAR), offset)
            return image
        cols = 1 if n == 1 else 2
        rows = 1 if n < 3 else 2
        w, h = (768, 480) if n == 1 else (576, 360)
        if n > 1 and all(not stream.sequence for stream in streams.values()):
            w, h = 384, 240
        w, h = w // divisor, h // divisor
        output = Image.new("RGB", (cols * w, rows * h), (19, 24, 29))
        for i, (key, sample) in enumerate(group.items()):
            stream = streams[key]
            img = Image.frombytes("RGB", (stream.width, stream.height), sample.pixels, "raw", "BGRX")
            if img.size != (w, h):
                img = img.resize((w, h), Image.Resampling.BILINEAR)
            output.paste(img, ((i % cols) * w, (i // cols) * h))
        return output

    @classmethod
    def _compose(cls, selected, streams, *, focus=None):
        import numpy as np

        return np.stack(
            [
                np.asarray(cls._tile(dict(zip(selected, group, strict=True)), streams, focus=focus))
                for group in zip(*selected.values(), strict=True)
            ]
        )

    def start_preview(self):
        """Opt into a local observer once all authorized feeds have been attached."""
        with self.lock:
            if self.preview is None:
                return
            if self.closed or self.stopped.is_set():
                raise ValueError("cancelled")
            if not self.sources:
                raise ValueError("missing_window")
            self._preview_scope = tuple(self.sources.items())
            if self._previewer is None:
                self._previewer = Thread(target=self._preview_loop, name="Skydive preview", daemon=True)
                self._previewer.start()

    def _preview_frame(self, previous):
        # Overlapping pairs let the display track the capture rate without
        # consuming model slots or accepting an isolated/stale observation.
        with self.lock:
            scope = self._preview_scope
            if scope != tuple(self.sources.items()):
                return (), None
            selected = self._batch(2, preview=True)
            if not selected:
                return (), None
            latest = {key: pair[-1] for key, pair in selected.items()}
            oldest = min(sample.observed for sample in latest.values())
            if monotonic() - oldest > 0.5:
                return (), None
            serial = tuple((key, sample.number) for key, sample in latest.items())
            if serial == previous:
                return serial, None
        image = self._tile(latest, dict(scope), divisor=4)
        frame = (*image.size, image.tobytes())
        with self.lock:
            if scope != tuple(self.sources.items()) or monotonic() - oldest > 0.5:
                return (), None
            self._validate(self.stopped, selected)
        return serial, frame

    def _preview_loop(self):
        previous = ()
        try:
            while not self.stopped.is_set() and not self._subscriber_stop.is_set():
                try:
                    serial, frame = self._preview_frame(previous)
                except ValueError as exc:
                    if str(exc) != "stale_video":
                        return
                    serial, frame = (), None
                if self.stopped.is_set() or self._subscriber_stop.is_set():
                    return
                if serial != previous:
                    # No capture or model lock is held across the UI callback.
                    self.preview(frame)
                    previous = serial
                if self._subscriber_stop.wait(1 / FPS):
                    return
        except Exception:
            # A local display failure must not stop the model's subscription.
            pass
        finally:
            try:
                self.preview(None)
            except Exception:
                pass

    def _validate(self, token, selected):
        if token.is_set() or self.stopped.is_set() or self.closed:
            # A correction during encoding also invalidates frames queued by
            # the readers since selection, before a new interval was bound.
            if self._timeline_limit:
                self.mark()
            raise ValueError("interrupted")
        age = monotonic() - min(p[-1].sampled for p in selected.values())
        if not 0 <= age < 1 or any(p[0].observed <= self.since for p in selected.values()):
            raise ValueError("stale_video")
        if any(s.done.is_set() for s in self.sources.values()):
            raise ValueError("window_unavailable")
        return age

    def take(self, token, *, sequence, count=3, blocking=True, _incremental=False, focus=None):
        import numpy as np
        from .direct import encode

        limit = self._timeline_limit if not _incremental else 0
        if type(count) is not int or not 2 <= count <= 5 or (limit and count > limit):
            raise ValueError("invalid_frames")
        # A changed layout must never be spliced to history recorded with
        # a different layout. Only fresh, local RGB turns can request it.
        if focus is not None and (
            focus not in self.sources
            or self._timeline_limit
            or not self.compact
            or not sequence
            or _incremental
        ):
            raise ValueError("invalid_feed")
        history = []
        prior = None
        end = monotonic() + 9
        while True:
            if self.stopped.is_set() or token.is_set() or self.closed:
                if limit:
                    self.mark()
                raise ValueError("interrupted")
            with self.lock:
                if limit:
                    self._check_interval(token)
                selected = self._batch(count)
                if selected:
                    if limit:
                        scope = tuple(self.sources.items())
                        if self._interval is not None:
                            prior = self._interval.through
                            history = self._interval.before(selected, limit - count)
                    self._interval = None
                    self.last = {k: v[-1].number for k, v in selected.items()}
                    break
            if not blocking:
                return None
            if monotonic() >= end:
                raise ValueError("video_timeout")
            sleep(0.025)
        rgb = (
            self._compose(selected, self.sources, focus=focus)
            if focus
            else self._compose(selected, self.sources)
        )
        _, h, w, _ = rgb.shape
        timing = {}
        ranges = {k: [p[0].number, p[-1].number] for k, p in selected.items()}
        duration = max(p[-1].sampled - p[0].sampled for p in selected.values())
        fps = FPS
        if limit:
            times = [point.sampled for point in history]
            times.extend(min(p[i].sampled for p in selected.values()) for i in range(count))
            if history:
                duration = times[-1] - times[0]
                for k in ranges:
                    ranges[k][0] = history[0].numbers[k]
                count += len(history)
                if sequence:
                    # Ordered RGB takes an average rate. MP4 stays at 6 fps to
                    # fit the bounded encoder, with source time reported separately.
                    fps = min(12, round((count - 1) / duration, 4))
            timing = dict(
                timeline=True,
                history_frames=len(history),
                capture_fps=FPS,
                source_offsets_ms=[round(1000 * (t - times[0])) for t in times],
                source_span_ms=round(1000 * (times[-1] - times[0])),
                prior_interval_ms=round(1000 * (times[-1] - prior)) if prior is not None else 0,
                playback_ms=round(1000 * count / fps),
            )
            if history:
                joined = np.empty((count, h, w, 3), dtype=np.uint8)
                joined[len(history) :] = rgb
                for i in range(len(history) - 1, -1, -1):
                    joined[i] = np.frombuffer(history.pop().rgb, dtype=np.uint8).reshape(h, w, 3)
                rgb = joined
        if sequence:
            payload = rgb
        else:
            with self.lock:
                self._validate(token, selected)
            bgra = np.empty((count, h, w, 4), dtype=np.uint8)
            bgra[..., :3] = rgb[..., ::-1]
            bgra[..., 3] = 255
            payload = encode(bgra.tobytes(), w, h, FPS, frames=count)
        # Serialize preview delivery with close() so a cleared view stays cleared.
        with self.lock:
            age = self._validate(token, selected)
            if limit and scope != tuple(self.sources.items()):
                raise ValueError("selected_window_changed")
            if self.preview and self._previewer is None:
                sample = rgb[-1, ::4, ::4]
                self.preview((sample.shape[1], sample.shape[0], sample.tobytes()))
                age = self._validate(token, selected)
            if limit:
                self._interval = _Interval(token, scope, times[-1])
            self._grid = {k: rolling.sample(pair[-1].pixels) for k, pair in selected.items()}
            self.delivered += count
        meta = dict(
            app="native",
            realtime=True,
            frames=count,
            fps=fps,
            width=w,
            height=h,
            age_ms=round(age * 1000),
            mime="image/jpeg" if sequence else "video/mp4",
            windows=list(selected),
            detail_view=focus
            or next((k for k, v in self.sources.items() if getattr(v, "detail", False) is True), None),
            ranges=ranges,
            duration_ms=round(1000 * duration),
            **timing,
        )
        return payload, meta

    def motion(self, token):
        """Inspect changes without consuming the next aligned interval."""
        with self.lock:
            if self.stopped.is_set() or token.is_set() or self.closed:
                raise ValueError("interrupted")
            self._check_interval(token)
            if not self._grid or tuple(self._grid) != tuple(self.sources):
                return 0.
            selected = self._batch(2)
            if not selected:
                return 0.
            return max(rolling.motion(self._grid[k], rolling.sample(pair[-1].pixels))
                       for k, pair in selected.items())

    def incremental(self, token):
        result = self.take(token, sequence=True, count=2, blocking=False, _incremental=True)
        if result is not None:
            clip, meta = result
            self.feed_updates += 1
            return clip, meta["fps"]
        return None

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._grid.clear()
            self._interval = None
            self._subscriber_stop.set()
        try:
            self.stack.close()
        finally:
            if self._collector is not None and self._collector is not current_thread():
                self._collector.join(timeout=1)
            if self._previewer is not None:
                if self._previewer is not current_thread():
                    self._previewer.join(timeout=1)
            elif self.preview:
                self.preview(None)
