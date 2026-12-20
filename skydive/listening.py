"""Explicit continuous Korean dictation. The UI receives events, never microphone bytes."""
from collections import deque
from contextlib import suppress
import json
import math
import os
from pathlib import Path
from queue import Full, Queue
import select
import stat
import subprocess
import sys
from threading import Event, Lock, RLock, Thread

if __name__ == "__main__":
    # Executed via python -I, independent of the caller's working directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skydive import voice

IDLE_SECONDS = 60
ERRORS = voice.ERRORS | {"recognizer_busy"}


class _Gate:
    """20 ms RMS gate with pre-roll and hysteresis. Whisper also checks Silero VAD."""

    def __init__(self, rate):
        if type(rate) is not int or not 8000 <= rate <= 192000:
            raise ValueError("microphone_unavailable")
        self.rate = rate
        self.samples = round(rate * .020)
        self.size = 4 * self.samples
        self.lead = deque(maxlen=30)  # up to 600 ms for quiet, late-detected speech
        self.noise = .001
        self.idle = self.voiced = self.quiet = self.zeros = 0
        self.audio = None
        self.soft = False
        self.hesitant = False
        self.window = None
        self.band_levels = deque(maxlen=3)

    def _speech_band(self, samples):
        """Additional test only for the low-level path, never a VAD substitute."""
        import numpy as np

        if self.window is None:
            self.window = np.hanning(self.samples).astype(np.float32)
        power = np.abs(np.fft.rfft(samples * self.window)) ** 2
        # Each 20 ms block has ~50 Hz bins. Require mostly speech-band power
        # and reject steady hum/tones concentrated in a single Hann main lobe.
        band = power[2:73]  # 100–3600 Hz
        total = float(power.sum())
        energy = float(band.sum())
        peak = float((band[:-2] + band[1:-1] + band[2:]).max())
        if not (energy > .60 * total and .12 * total < peak < energy - .05 * total):
            return False
        # Even multi-tone machinery can span the speech band, but its
        # windowed power tends to stay flat over three consecutive blocks.
        self.band_levels.append(energy)
        return len(self.band_levels) < 3 or max(self.band_levels) > 1.2 * min(self.band_levels)

    def _endpoint(self):
        # Keep the original half second for fragments, longer commands, noisy
        # rooms and speakers who have already paused mid-sentence. A clear
        # short command can finish after 320 ms, a softer one after 380 ms.
        if not 15 <= self.voiced <= 75 or self.noise > .0012 or self.hesitant:
            return 25
        return 19 if self.soft else 16

    def feed(self, block):
        import numpy as np

        if len(block) != self.size:
            raise ValueError("microphone_unavailable")
        samples = np.frombuffer(block, dtype="<f4")
        rms = math.sqrt(float(samples @ samples) / self.samples)
        if not math.isfinite(rms):
            raise ValueError("microphone_unavailable")
        # A physically disconnected input (including some closed MacBooks)
        # can keep emitting digital zero. Quiet room noise is not a fault.
        self.zeros = 0 if samples.any() else self.zeros + self.samples
        if self.zeros >= 3 * self.rate:
            return "error", "microphone_silent"
        if self.audio is None:
            self.lead.append(block)
            self.idle += self.samples
            strong = rms >= max(.005, self.noise * 3)
            soft = (not strong and self.idle >= .3 * self.rate
                    and rms >= max(.0015, self.noise * 4) and self._speech_band(samples))
            if not soft:
                self.band_levels.clear()
            if strong or soft:
                self.soft |= soft
                self.voiced += 1
                if self.voiced >= 3:  # reject isolated clicks, notify after 60 ms
                    self.audio = bytearray().join(self.lead if self.soft else list(self.lead)[-12:])
                    self.band_levels.clear()
                    self.lead.clear()
                    self.quiet = self.idle = 0
                    self.hesitant = False
                    return "speech_start", None
            else:
                self.noise = .97 * self.noise + .03 * rms
                self.voiced = 0
                self.soft = False
            if self.idle >= self.rate * IDLE_SECONDS:
                return "idle", None
        else:
            self.audio.extend(block)
            if rms >= max(.001 if self.soft else .0028, self.noise * 1.6):
                self.voiced += 1
                self.hesitant |= self.quiet >= 10  # a prior pause of at least 200 ms
                self.quiet = 0
            else:
                self.quiet += 1
            if self.quiet >= self._endpoint() or len(self.audio) >= self.rate * voice.MAX_SECONDS * 4:
                utterance, self.audio = self.audio, None
                voiced, self.voiced = self.voiced, 0
                self.soft = False
                if voiced < 6:
                    return "no_speech", None
                del utterance[self.rate * voice.MAX_SECONDS * 4:]
                return "phrase", utterance
        return None, None


def _renewed(fd):
    """Only an affirmative reply from the microphone owner extends one minute."""
    if fd is None:
        return False
    try:
        return bool(select.select([fd], [], [], 1)[0]) and os.read(fd, 1) == b"+"
    except (OSError, ValueError):
        return False


def _worker(source, emit, *, renewal=None, language="ko"):
    """One offline model per opt-in session. Keep hearing onsets while decoding."""
    model = voice._load_whisper(streaming=True)
    emit("loaded")
    header = voice._packet(source.readline(1024))
    if header.get("format") != "f32le":
        raise ValueError("microphone_unavailable")
    gate = _Gate(header.get("rate"))
    pending = Queue(maxsize=2)

    def recognize():
        while (pcm := pending.get()) is not None:
            try:
                text = voice._transcribe_pcm(gate.rate, pcm, model=model, **({"language": language} if language != "ko" else {}))
                emit("text", " ".join(text.split()))
            except Exception as exc:
                if str(exc) == "no_speech":
                    emit("no_speech")
                else:
                    emit("error", "recognition_failed")
                    return
            finally:
                pcm[:] = bytes(len(pcm))

    decoder = Thread(target=recognize, daemon=True)
    decoder.start()
    try:
        emit("ready")
        while True:
            event, pcm = gate.feed(source.read(gate.size))
            if event == "phrase":
                try:
                    pending.put_nowait(pcm)
                except Full:
                    raise ValueError("recognizer_busy") from None
            elif event == "error":
                emit(event, pcm)
                return
            elif event:
                emit(event)
                if event == "idle":
                    if not _renewed(renewal):
                        return
                    gate.idle = 0
    finally:
        with suppress(Full):
            pending.put_nowait(None)
        decoder.join(timeout=.3)


def _main():
    if (sys.argv[1:] != ["--worker"] or not stat.S_ISFIFO(os.fstat(0).st_mode)
            or not stat.S_ISFIFO(os.fstat(1).st_mode)):
        return 1
    output = Lock()

    def emit(event, text=""):
        with output:
            print(json.dumps(dict(event=event, text=text)), flush=True)

    try:
        fd = os.environ.get("SKYDIVE_IDLE_FD")
        if fd is not None:
            fd = int(fd)
            if fd < 3 or not stat.S_ISFIFO(os.fstat(fd).st_mode):
                return 1
        _worker(sys.stdin.buffer, emit, renewal=fd, language=os.getenv("SKYDIVE_SPEECH_LANGUAGE", "ko"))
    except Exception as exc:
        code = str(exc)
        emit("error", code if code in ERRORS else "recognition_failed")
        return 1
    return 0


def _receive(worker, timeout):
    if not select.select([worker.stdout], [], [], timeout)[0]:
        raise ValueError("voice_timeout")
    try:
        packet = json.loads(worker.stdout.readline(16384))
    except (ValueError, RecursionError):
        raise ValueError("recognition_failed") from None
    if not isinstance(packet, dict) or not isinstance(packet.get("text"), str):
        raise ValueError("recognition_failed")
    event, text = packet.get("event"), packet["text"]
    if event == "error":
        raise ValueError(text if text in ERRORS else "recognition_failed")
    if event == "text" and text.strip() and text.isprintable() and len(text) <= 2000:
        return event, text
    if event in ("loaded", "ready", "speech_start", "no_speech", "idle") and not text:
        return event, ""
    raise ValueError("recognition_failed")


class Listener:
    """One session. start/stop are nonblocking; callbacks run on the listener thread.

    Events: ready, speech_start, text, no_speech, error, closed. Unless the
    locally opted-in job is still active, a silent minute ends the session.
    """

    def __init__(self, callback, *, language="ko"):
        if language not in ("ko", "en"):
            raise ValueError("invalid_language")
        self.language = language
        self.callback = callback
        self.closed = Event()
        self._stop = Event()
        self._lock = Lock()
        self._children = []
        self._started = False
        self._dispatch = RLock()
        self._ready = False
        self._pending = 0
        self._held = None
        self._job = None

    def start(self):
        with self._lock:
            if not self._started:
                self._started = True
                Thread(target=self._run, daemon=True, name="Skydive listener").start()
        return self

    def stop(self):
        self._stop.set()
        with self._lock:
            for child in reversed(self._children):
                if child.poll() is None:
                    with suppress(ProcessLookupError):
                        child.kill()
        with self._dispatch:
            self._held = None
            self._pending = 0
            self._ready = False
            self._job = None

    def during_job(self, active):
        """Only the current LiveDesk owner may renew this listener while idle."""
        with self._dispatch:
            if (not callable(active) or self._stop.is_set() or self._held is not None
                    or self._job is not None):
                return False
            self._job = active
            return True

    def _active_job(self):
        with self._dispatch:
            if self._stop.is_set() or not self._ready or self._held is not None or self._job is None:
                return False
            try:
                return self._job() is True
            except Exception:
                return False

    def hold(self):
        """Hold subsequent events during an approved switch of callback.

        Safe inside the first text callback. The caller must either hand off
        this same listener to the approved job or stop it on failure.
        """
        with self._dispatch:
            if not self._ready or self._stop.is_set():
                return False
            if self._held is None:
                self._held = []
            self._job = None
            return True

    def handoff(self, callback):
        """Synchronously attach a new consumer without reopening the mic/model.

        No completed transcript is replayed. In-flight speech still has to
        suspend the new consumer until its matching text or no_speech event.
        """
        with self._dispatch:
            if not callable(callback) or not self._ready or self._stop.is_set():
                return False
            held, self._held = self._held or [], None
            self._job = None
            self.callback = callback
            self._deliver("ready", "")
            for _ in range(self._pending):
                self._deliver("speech_start", "")
            for kind, text in held:
                self._emit(kind, text)
            return not self._stop.is_set()

    def _spawn(self, argv, source, destination, *, renewal=None):
        with self._lock:
            if self._stop.is_set():
                raise ValueError("cancelled")
            env = voice._environment()
            if renewal is not None:
                env["SKYDIVE_IDLE_FD"] = str(renewal)
                env["SKYDIVE_SPEECH_LANGUAGE"] = self.language
            child = subprocess.Popen(argv, stdin=source, stdout=destination, stderr=subprocess.DEVNULL,
                                     bufsize=0, env=env, pass_fds=() if renewal is None else (renewal,))
            self._children.append(child)
            return child

    def _session(self):
        if not voice.DICTATE.is_file():
            raise ValueError("voice_unavailable")
        if not voice._model(streaming=True):
            raise ValueError("on_device_unavailable")
        # Keep the one-byte renewal channel separate from the microphone PCM
        # pipe. Neither the Swift helper nor a client can extend a session.
        renewal, grant = os.pipe()
        with os.fdopen(grant, "wb", buffering=0) as permission:
            with os.fdopen(renewal, "rb") as lease:
                read_fd, write_fd = os.pipe()
                with os.fdopen(read_fd, "rb") as audio, os.fdopen(write_fd, "wb") as output:
                    worker = self._spawn([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker"],
                                         audio, subprocess.PIPE, renewal=lease.fileno())
                    if _receive(worker, 45)[0] != "loaded":
                        raise ValueError("recognition_failed")
                    self._spawn([voice.DICTATE, "--stream"], subprocess.PIPE, output)
            self._events(worker, permission)

    def _events(self, worker, permission):
        if _receive(worker, 40)[0] != "ready":
            raise ValueError("microphone_unavailable")
        self._emit("ready")
        while not self._stop.is_set():
            event, text = _receive(worker, IDLE_SECONDS + 15)
            if event == "idle":
                if self._active_job():
                    permission.write(b"+")
                    continue
                self._emit("no_speech")
                return
            if event not in ("speech_start", "no_speech", "text"):
                raise ValueError("recognition_failed")
            self._emit(event, text)

    def _emit(self, event, text=""):
        with self._dispatch:
            if self._stop.is_set() and event != "closed":
                return
            if event in ("error", "closed"):
                self._ready = False
                self._pending = 0
                self._held = None
            elif event == "ready":
                self._ready = True
            elif self._held is not None:
                # Never silently lose a stop command or accumulate unbounded
                # text when the UI stalls. Fail closed on the old owner.
                if len(self._held) >= 16:
                    self._held = None
                    self._ready = False
                    self._deliver("error", "recognizer_busy")
                    self.stop()
                else:
                    self._held.append((event, text))
                return
            elif event == "speech_start":
                self._pending += 1
            elif event in ("text", "no_speech"):
                self._pending = max(0, self._pending - 1)
            self._deliver(event, text)

    def _deliver(self, event, text):
        if not self._stop.is_set() or event == "closed":
            try:
                self.callback(event, text)
            except Exception:
                self.stop()

    def _run(self):
        try:
            if not self._stop.is_set():
                self._session()
        except Exception as exc:
            code = str(exc)
            self._emit("error", code if code in ERRORS else "voice_unavailable")
        finally:
            self.stop()
            for child in reversed(self._children):
                child.wait()
                for pipe in (child.stdin, child.stdout):
                    if pipe:
                        pipe.close()
            self._children.clear()
            self._emit("closed")
            self.closed.set()


if __name__ == "__main__":
    raise SystemExit(_main())
