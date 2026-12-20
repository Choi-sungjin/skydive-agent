"""Opt-in Korean drafts and readback. No agent calls or automatic submission."""
from contextlib import ExitStack
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock

DICTATE = Path(__file__).resolve().parents[1] / ".build/dictate"
SAY = Path("/usr/bin/say")
MAX_SECONDS = 20
ERRORS = {"speech_permission_required", "microphone_permission_required", "on_device_unavailable",
          "microphone_unavailable", "microphone_silent", "cancelled", "no_speech", "recognition_failed",
          "voice_unavailable", "voice_timeout", "speaker_unavailable"}


def _model(*, streaming=False):
    """Only use complete local snapshots. Never pass a repository ID to the loader."""
    if find_spec("faster_whisper") is None:
        return None
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface")
    hub = Path(os.environ.get("HF_HUB_CACHE") or home / "hub")
    for size in (("base", "small") if streaming else ("small", "base")):
        root = hub / f"models--Systran--faster-whisper-{size}" / "snapshots"
        for folder in sorted(root.glob("*")):
            if all((folder / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")):
                return folder
    return None


def _environment():
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "HF_HUB_OFFLINE": "1",
           "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    for key in ("HF_HOME", "HF_HUB_CACHE"):
        if os.getenv(key):
            env[key] = os.environ[key]
    return env


def status():
    """Noninteractive readiness probe. Never open the microphone or request access."""
    info = dict(ok=False, native=False, microphone=False, speech=False, fallback=_model() is not None,
                speaker=SAY.is_file(), error="voice_unavailable")
    if not DICTATE.is_file():
        return info
    try:
        probe = subprocess.run([DICTATE, "--status"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=_environment(), timeout=5, check=True)
        raw = json.loads(probe.stdout)
        if not isinstance(raw, dict):
            return info
        info["microphone"] = raw.get("microphone") is True
        info["speech"] = raw.get("speech") is True
        info["native"] = info["speech"] and raw.get("available") is True
        if info["native"] or info["fallback"]:
            info["ok"] = info["microphone"]
            info["error"] = "" if info["ok"] else "microphone_permission_required"
        elif isinstance(raw.get("error"), str) and raw["error"] in ERRORS:
            info["error"] = raw["error"]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return info


class _OneShot:
    """Cancellation reaches the audio engine or model worker even during inference."""

    def __init__(self):
        self._lock = Lock()
        self._cancelled = Event()
        self._child = None
        self._used = False

    def _check(self):
        if self._cancelled.is_set():
            raise ValueError("cancelled")

    def _begin(self):
        with self._lock:
            self._check()
            if self._used:
                raise ValueError("voice_unavailable")
            self._used = True

    def cancel(self):
        with self._lock:
            self._cancelled.set()
            if self._child and self._child.poll() is None:
                self._child.kill()

    terminate = cancel

    def _run(self, args, timeout, *, data=None, capture=False, failure="voice_unavailable"):
        try:
            with ExitStack() as cleanup:
                source = subprocess.PIPE
                if capture:
                    # A dedicated control pipe stays open while communicate drains PCM.
                    read_fd, write_fd = os.pipe()
                    source = cleanup.enter_context(os.fdopen(read_fd, "rb"))
                    control = cleanup.enter_context(os.fdopen(write_fd, "wb", buffering=0))
                with self._lock:
                    self._check()
                    if capture:
                        if self._finished:
                            raise ValueError("no_speech")
                        self._control = control
                    self._child = proc = subprocess.Popen(
                        args, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        env=_environment())
                try:
                    output, _ = proc.communicate(input=data, timeout=timeout)
                    self._check()
                    if proc.returncode:
                        raise ValueError(failure)
                    return output
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise ValueError("voice_timeout") from None
                finally:
                    with self._lock:
                        self._child = None
                        if capture:
                            self._control = None
        except OSError:
            self._check()
            raise ValueError(failure) from None


def _packet(output):
    try:
        result = json.loads(output)
    except (ValueError, TypeError):
        raise ValueError("recognition_failed") from None
    if not isinstance(result, dict):
        raise ValueError("recognition_failed")
    if result.get("ok") is not True:
        code = result.get("error")
        raise ValueError(code if isinstance(code, str) and code in ERRORS else "recognition_failed")
    return result


class Recorder(_OneShot):
    """Create per click, call listen on a worker, finish/cancel from the UI."""

    def __init__(self):
        super().__init__()
        self._control = None
        self._finished = False
        self.backend = None

    def finish(self):
        """Finalize the current draft. A second call cannot start another recording."""
        with self._lock:
            if self._finished or self._cancelled.is_set():
                return
            self._finished = True
            if self._control is not None:
                try:
                    self._control.write(b"finish\n")
                except (OSError, ValueError):
                    pass  # The helper may already have finished on silence.

    def listen(self):
        self._begin()
        info = status()
        self._check()
        if info["error"] == "voice_unavailable":
            raise ValueError("voice_unavailable")
        whisper = not info["native"] and info["fallback"]
        self.backend = "whisper" if whisper else "apple"
        raw = self._run([DICTATE, "--capture" if whisper else "--listen"], 58, capture=True)
        result = _packet(raw)
        if whisper:
            # A local, killable worker handles inference. No audio files or argv payloads.
            raw = self._run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--decode"],
                            25, data=raw, failure="recognition_failed")
            result = _packet(raw)
        self._check()
        text = result.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("no_speech")
        return " ".join(text.split())


class Speaker(_OneShot):
    """Explicit readback only. The fixed voice reads plain text via stdin."""

    def speak(self, text):
        self._begin()
        if not isinstance(text, str) or not text.strip() or not SAY.is_file():
            raise ValueError("speaker_unavailable")
        # Remove speech synthesizer command delimiters, including untrusted model output.
        plain = " ".join(text.replace("[", "").replace("]", "").replace("\x00", "").split())
        if not plain:
            raise ValueError("speaker_unavailable")
        self._run([SAY, "-v", "Yuna", "-f", "-"], 180,
                  data=plain[:2000].encode("utf-8"), failure="speaker_unavailable")


def _load_whisper(*, streaming=False):
    from faster_whisper import WhisperModel

    path = _model(streaming=streaming)
    if not path:
        raise ValueError("on_device_unavailable")
    model = WhisperModel(str(path), local_files_only=True, device="cpu", compute_type="int8", cpu_threads=4)
    if streaming:
        # Initialize the bundled, cached Silero VAD during opt-in setup, before
        # announcing readiness. No decoding or microphone access occurs here.
        from faster_whisper.vad import get_vad_model
        get_vad_model()
    return model


def _transcribe_pcm(rate, pcm, *, model=None, language="ko"):
    if language not in ("ko", "en"):
        raise ValueError("recognition_failed")
    import av
    import numpy as np

    if type(rate) is not int or not 8000 <= rate <= 192000:
        raise ValueError("recognition_failed")
    audio = np.frombuffer(pcm, dtype="<f4")
    if not 0 < len(audio) <= rate * MAX_SECONDS or not np.isfinite(audio).all():
        raise ValueError("recognition_failed")
    if float(np.max(np.abs(audio))) < 0.004:
        raise ValueError("no_speech")
    if rate != 16000:
        frame = av.AudioFrame.from_ndarray(audio.reshape(1, -1), format="flt", layout="mono")
        frame.sample_rate = rate
        converter = av.AudioResampler(format="flt", layout="mono", rate=16000)
        converted = converter.resample(frame) + converter.resample(None)
        audio = np.concatenate([frame.to_ndarray().reshape(-1) for frame in converted])
    streaming = model is not None
    if not streaming:
        model = _load_whisper()
    elif len(audio) <= 3 * 16000:
        # The streaming gate has already required sustained speech. Give VAD
        # a usable level on quiet short phrases without amplifying silence,
        # modifying the caller's PCM, or removing the final speech check.
        peak = float(np.max(np.abs(audio)))
        if peak < .004:
            raise ValueError("no_speech")
        if peak < .12:
            audio = audio * min(8., .12 / peak)
    segments, _ = model.transcribe(audio, language=language, task="transcribe",
                                   beam_size=2 if streaming else 5, temperature=0,
                                   condition_on_previous_text=False, vad_filter=True,
                                   vad_parameters=({"min_speech_duration_ms": 90, "min_silence_duration_ms": 350,
                                                    "speech_pad_ms": 160} if streaming else None),
                                   hotwords=None)
    text = " ".join(segment.text.strip() for segment in segments).strip()
    if not text:
        raise ValueError("no_speech")
    return text


def _transcribe(packet):
    import base64
    return _transcribe_pcm(packet.get("rate"), base64.b64decode(packet["pcm"], validate=True))


if __name__ == "__main__" and sys.argv[1:] == ["--decode"]:
    try:
        sample = _packet(sys.stdin.buffer.read(21_000_000))
        reply = dict(ok=True, text=_transcribe(sample))
    except Exception as exc:
        reply = dict(ok=False, error="no_speech" if str(exc) == "no_speech" else "recognition_failed")
    print(json.dumps(reply))
