"""In-process, per-job steering. No microphone activation or injection over IPC."""
import re
from threading import Condition, Event
from time import monotonic

from .commands import valid_prose
from .hangul import compose


# Only a complete, unambiguous utterance changes the local session.
# Mixed instructions, negatives and quoted text go to the selected model.
_CONTROL = {
    "cancelled": ("정지", "중지", "멈춰", "그만", "작업중지", "작업취소", "작업을취소", "그만해",
                  "작업중단", "실행중지", "전부멈춰", "stop", "cancel", "stopnow", "cancelthetask"),
    "paused": ("잠깐", "잠시만", "잠깐만", "기다려", "잠깐기다려", "잠깐만기다려", "잠시만기다려",
               "일시정지", "잠시멈춰", "잠깐멈춰", "작업일시정지", "pause", "wait", "holdon"),
    "resumed": ("계속", "계속해", "재개", "다시시작", "다시진행", "계속진행", "이어서해",
                "하던일계속해", "하던일이어서해", "resume", "continue", "keepgoing", "goon"),
}


def voice_control(text):
    key = re.sub(r"[\s.!?,。]+", "", text.casefold())
    for result, choices in _CONTROL.items():
        for word in choices:
            if word.isascii():
                if key in (word, "please"+word, word+"please"):
                    return result
            elif key in (word, word+"줘", word+"주세요", word+"해", word+"해줘", word+"해주세요"):
                return result
    return None


class Turn:
    """Soft cancellation is permanent for this decision, independent of emergency stop."""
    def __init__(self, stop, number, messages, generation=0, voice=False):
        self.voice = voice
        self.generation = generation
        self.stop = stop
        self.obsolete = Event()
        self.revision = number
        self.messages = messages

    def is_set(self):
        return self.stop.is_set() or self.obsolete.is_set()

    def wait(self, timeout=None):
        end = None if timeout is None else monotonic() + timeout
        while not self.is_set():
            left = .04 if end is None else min(.04, end - monotonic())
            if left <= 0:
                return self.is_set()
            self.obsolete.wait(left)
        return True


class Steering:
    """Only the local desk holds the writer. A fresh turn sees a frozen set of updates."""
    def __init__(self, stop):
        self.stop = stop
        self.changed = Condition()
        self.generation = self.revision = self.pending = self.received = self.interruptions = 0
        self.paused = self.closed = self.cancelled = False
        self.voice = False
        self.messages = []
        self.turn = None
        self.latest = None
        self.samples = 0
        self.microphone=False
        self.views = ()
        self.vision_turns = 0
        self.live_updates = 0
        self.cue_label = self.cue_move = ""
        self.cue_until = 0.
        self.observation = ""

    def local_microphone(self,enabled):
        with self.changed:
            self.microphone=bool(enabled and not self.closed)
            self.changed.notify_all()

    def visual_state(self, views, turns, updates, *, cue="", move="", until=0., reply=""):
        """Session-local display state. Never transmitted over the public socket."""
        with self.changed:
            if not self.closed:
                self.views=tuple(views)
                self.vision_turns=turns
                self.live_updates=updates
                self.cue_label=cue
                self.cue_move=move
                self.cue_until=until
                self.observation=reply[:320]

    def preview(self, frame):
        with self.changed:
            if not self.closed:
                self.latest = frame
                self.samples += int(frame is not None)

    def _interrupt(self):
        self.generation += 1
        if self.turn is not None and not self.turn.obsolete.is_set():
            self.turn.obsolete.set()
            self.interruptions += 1
        self.changed.notify_all()

    def pause_for_draft(self):
        """Hold the current operation until an owner sends or resumes it."""
        with self.changed:
            if not self.closed and not self.stop.is_set():
                self.paused = True
                self._interrupt()

    def speaking(self):
        with self.changed:
            if not self.closed:
                self.pending += 1
                self._interrupt()

    def silence(self, *, reset=False):
        with self.changed:
            self.pending = 0 if reset else max(0, self.pending-1)
            self.changed.notify_all()

    def microphone_lost(self):
        """Never continue an interrupted instruction we may have misheard."""
        with self.changed:
            if not self.closed and self.pending:
                self.paused = True
                self._interrupt()
            self.pending = 0
            self.changed.notify_all()

    def submit(self, text, *, voice=False):
        with self.changed:
            if voice:
                self.silence()
            if self.closed or self.stop.is_set() or self.cancelled:
                return "closed"
            if not valid_prose(text, 1000):
                return "invalid"
            text = compose(text.strip())
            command = voice_control(text)
            self._interrupt()
            if command == "cancelled":
                self.cancelled = True
                self.stop.set()
                return "cancelled"
            if command == "paused":
                self.paused = True
                return "paused"
            self.paused = False
            if command == "resumed":
                return "resumed"
            if len(self.messages) >= 16 or sum(map(len,self.messages)) + len(text) > 4000:
                self.paused = True
                return "full"
            self.messages.append(text)
            self.revision += 1
            self.voice = voice
            self.received += int(voice)
            return "accepted"

    def begin(self, deadline):
        with self.changed:
            while self.paused or self.pending:
                if self.closed or self.stop.is_set():
                    raise ValueError("cancelled")
                if monotonic() >= deadline:
                    raise ValueError("live_timeout")
                self.changed.wait(.05)
            if self.closed or self.stop.is_set():
                raise ValueError("cancelled")
            self.turn = Turn(self.stop, self.revision, tuple(self.messages), self.generation, self.voice)
            return self.turn

    def commit(self, token):
        """Reserve exactly one step. Already dispatched OS actions cannot be recalled."""
        with self.changed:
            if (self.turn is not token or self.closed or token.is_set() or
                    self.paused or self.pending or self.revision != token.revision):
                return False
            self.turn = None
            return True

    def current(self, token):
        """Check again after blocking preparation, before a new OS side effect."""
        with self.changed:
            return (not self.closed and not token.is_set() and not self.paused and not self.pending
                    and token.generation == self.generation and token.revision == self.revision)

    def seal(self, token, *, settle_local_until=None):
        """Avoid racing a new voice onset or text update against final verification."""
        with self.changed:
            if settle_local_until is not None:
                # A completed local-only action must not start sending video
                # just because the VAD detected noise with no new transcript.
                while (self.pending or self.paused) and token.revision == self.revision:
                    if self.stop.is_set() or self.closed:
                        return False
                    if monotonic() >= settle_local_until:
                        raise ValueError("live_timeout")
                    self.changed.wait(.05)
            if (self.closed or self.stop.is_set() or self.pending or self.paused or token.revision != self.revision
                    or (settle_local_until is None and token.generation != self.generation)):
                return False
            self.finish()
            return True

    def finish(self):
        with self.changed:
            self.closed = True
            self.microphone=False
            self.views=()
            self.cue_label=self.cue_move=self.observation=""
            self.messages.clear()
            self.latest = None
            self.turn = None
            self.changed.notify_all()
