"""Fresh visual decisions for single-input transports.

These are separate requests to the *same* profile. They are never counted as
in-turn updates. A job owns one decision and at most two workers at a time.
Neither worker may dispatch an action or touch desktop state.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from .frame_media import LOCALS


# An observation must contain two distinct source times. Do not probe static
# windows with repeated provider calls. The initial load of a serial local
# runner can be costly; only supersede it once, early, or after a scene cut.
FIRST_CHECK = 0.85
CHECK_INTERVAL = 0.25
MOTION = 0.001
SCENE_CUT = 0.12
# One original request plus at most three refreshes. Only a continuous
# cloud observer may recycle the secondary slot, and only on new motion.
RECHECK_DELAYS = (18., 24.)
FATAL = frozenset((
    "unexpected_provider_tool", "model_not_confirmed", "selected_window_changed",
    "protected_window", "artifact_changed", "usage_limit", "quota", "auth",
    "login_required", "subscription_login_required", "provider_cleanup_failed",
    "video_transport_unavailable", "invalid_video", "incomplete_video",
))


def summary(events):
    """Transport handoffs and received/selected replies, never same-turn ACKs."""
    totals = dict(attempts=0, sent=0, replied=0, selected=0)
    for event in events:
        if not event.get("fresh"):
            continue
        for report in event.get("refreshes", [event]):
            totals["attempts"] += 1
            totals["sent"] += int(report.get("sent") is True)
            totals["replied"] += int(report.get("replied") is True)
        totals["selected"] += int(event.get("selected") is True)
    return totals


def sample(bgra):
    """A small, private sample grid for scheduling. Never sent to providers."""
    return bgra[::max(1, len(bgra) // 12288 | 1)]


def motion(previous, current):
    """Fraction of changed channel samples. Never used to infer an action."""
    import numpy as np

    if len(previous) != len(current) or not current:
        raise ValueError("stream_format_changed")
    a = np.frombuffer(previous, dtype=np.uint8)
    b = np.frombuffer(current, dtype=np.uint8)
    return float(np.mean(np.abs(a.astype(np.int16) - b) >= 20))


@dataclass
class _Attempt:
    parent: object
    abort: Event = field(default_factory=Event)
    worker: Thread | None = None
    answer: object = field(default=None, repr=False)
    error: BaseException | None = field(default=None, repr=False)
    uploaded: bool = False
    report: dict = field(default_factory=dict)

    def media_sent(self):
        """A complete request was written to the CLI or loopback connection."""
        self.uploaded = True

    def is_set(self):
        return self.parent.is_set() or self.abort.is_set()

    def wait(self, timeout):
        deadline = monotonic() + timeout
        while not self.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            self.abort.wait(min(remaining, 0.025))
        return self.is_set()

    def start(self, invoke, packet, fresh, done):
        def run():
            try:
                if not self.is_set():
                    self.answer = invoke(packet, self, fresh)
            except BaseException as exc:
                self.error = exc.with_traceback(None)
            finally:
                done.put(self)

        self.worker = Thread(target=run, name="Skydive visual refresh" if fresh else "Skydive visual decision",
                             daemon=True)
        self.worker.start()

    def stop(self):
        self.abort.set()
        if self.worker:
            self.worker.join()
        if self.report:
            self.report.update(sent=self.uploaded, replied=self.answer is not None)


def decide(profile, turn, packet, *, invoke, changed, capture, journal, continuous=False):
    """Use one authorized source and a shared revision, returning (reply, metadata).

    Cloud CLIs race a fresh visual request against the original. A substantial
    scene change invalidates the older response outright. Serial loopback
    runners cancel before resubmission to avoid queuing another model load.
    Neither a moving scene nor a slow peer can starve the surviving request.
    """
    local = profile in LOCALS
    started = monotonic()
    due = started + FIRST_CHECK
    delays = iter(RECHECK_DELAYS if continuous and not local else ())
    entry = dict(mode="restart" if local else "overlap", fresh=False, selected=False)
    journal.append(entry)
    done = Queue()
    first = _Attempt(turn)
    attempts = [first]
    winner = newer = fresh = None
    try:
        if turn.is_set():
            raise ValueError("interrupted")
        first.start(invoke, packet, False, done)
        while True:
            if turn.is_set():
                raise ValueError("interrupted")
            wait = 0.03 if due is None else max(0.0, min(0.03, due - monotonic()))
            try:
                result = done.get(timeout=wait)
            except Empty:
                if due is None or monotonic() < due:
                    continue
                due = monotonic() + CHECK_INTERVAL
                change = changed()
                if change < MOTION or (local and monotonic() - started > 1.6 and change < SCENE_CUT):
                    continue
                if turn.is_set() or not done.empty():
                    continue
                candidate = capture()
                captured = monotonic()
                if not candidate:
                    continue
                if turn.is_set():
                    raise ValueError("interrupted")
                obsolete = local or change >= SCENE_CUT
                if not done.empty() and change < SCENE_CUT:
                    continue
                if newer is not None:
                    # Never recycle the primary just because a video is in motion.
                    # Reap the old peer before starting its replacement.
                    newer.stop()
                    if newer.error and str(newer.error) in FATAL:
                        raise newer.error
                    if not obsolete and not first.worker.is_alive():
                        continue
                if obsolete:
                    first.stop()
                    if first.error and str(first.error) in FATAL:
                        raise first.error
                if turn.is_set():
                    raise ValueError("interrupted")
                fresh = candidate
                meta = fresh[1]
                age = meta["age_ms"] + round(1000 * (monotonic() - captured))
                if not 0 <= age < 1000:
                    raise ValueError("stale_video")
                report = dict(superseded=obsolete, lag_ms=round(1000 * (monotonic() - started)),
                              frames=meta["frames"], age_ms=age)
                if "ranges" in meta:
                    report["ranges"] = meta["ranges"]
                newer = _Attempt(turn, report=report)
                attempts.append(newer)
                delay = None if obsolete else next(delays, None)
                due = None if delay is None else monotonic() + delay
                newer.start(invoke, fresh, True, done)
                continue
            if result.abort.is_set():
                continue
            if result.error:
                # A transient failure of a speculative CLI cannot invalidate
                # a still-pending primary. Stop spending on further refreshes.
                if (result is newer and not first.abort.is_set()
                        and isinstance(result.error, (ValueError, RuntimeError, OSError))
                        and str(result.error) not in FATAL):
                    due = None
                    continue
                raise result.error
            winner = result
            break
    finally:
        for attempt in attempts:
            attempt.abort.set()
        for attempt in attempts:
            attempt.stop()
        if newer is not None:
            entry.update(fresh=True, **newer.report)
            if len(attempts) > 2:
                entry["refreshes"] = [a.report for a in attempts[1:]]
        # Fail closed even when an unsafe provider reply and an interrupt
        # arrive together. Never use a successful peer to hide a tool call.
        for attempt in attempts:
            if attempt.error and str(attempt.error) in FATAL:
                raise attempt.error
    if turn.is_set():
        raise ValueError("interrupted")
    entry["selected"] = winner is newer
    return winner.answer, (fresh if winner is newer else packet)[1]
