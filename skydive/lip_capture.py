"""One local, cancellable camera take. No network, microphone, or persistent image files."""
import base64
import json
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic

import numpy as np

from . import lip_model
from .commands import valid_prose
from .hangul import compose
from .ipc import _unique_object
from .lipreading import MAX_GAP, Utterance, frame, signature

BINARY = Path(__file__).resolve().parents[1] / ".build/lip-capture"
LINE_LIMIT = 210000
ERRORS = {
    "camera_permission_required": "시스템 설정의 개인정보 보호 및 보안에서 실행 앱의 카메라 권한을 확인하세요.",
    "camera_unavailable": "카메라를 열 수 없습니다. 연결과 사용 중인 앱을 확인하세요.",
    "no_face": "얼굴이 보이지 않습니다. 밝은 곳에서 카메라를 정면으로 보세요.",
    "face_too_small": "카메라에 조금 더 가까이 다가와 주세요.",
    "face_angle": "입 주변이 가려지지 않게 정면을 보세요.",
    "landmarks_unavailable": "입술이 선명하게 보이도록 조명과 각도를 조정하세요.",
    "multiple_faces": "중앙 얼굴을 구별하기 어렵습니다. 정면에서 가운데에 맞춰 주세요.",
    "face_changed": "중앙 얼굴 추적이 끊겼습니다. 정면을 보고 다시 시도하세요.",
    "face_lost": "입술 추적이 끊겼습니다. 정면을 보고 다시 시도하세요.",
    "no_motion": "입술 움직임이 작습니다. 소리 없이 또렷하게 말해 보세요.",
    "waiting": "짧은 움직임은 건너뛰었습니다. 다음 문장을 계속 말하세요.",
    "too_short": "발음이 너무 짧습니다. 입을 다문 채 잠시 기다린 후 시작하세요.",
    "too_long": "짧은 문장으로 나누어 다시 시도하세요.",
    "capture_timeout": "카메라 응답이 늦어 중지했습니다.",
    "camera_setup": "입모양 입력 도구가 없습니다. build-native로 다시 빌드하세요.",
    "vocabulary_full": "단어장이 가득 찼습니다. 사용하지 않는 문구를 먼저 지워 주세요.",
    "invalid_label": "개인 단어나 문구는 한 줄, 64자 이내로 입력하세요.",
    "model_unavailable": "한국어 모델을 불러올 수 없습니다. 설치를 확인하거나 내 단어를 이용하세요.",
    "model_timeout": "한국어 예측 시간이 길어 중지했습니다. 잠시 후 다시 시도하세요.",
}


def packet(raw):
    if not raw or len(raw) > LINE_LIMIT or not raw.endswith(b"\n"):
        raise ValueError("camera_unavailable")
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if type(data) is not dict or data.get("ok") is not True:
        code = data.get("error") if isinstance(data, dict) else ""
        raise ValueError(code if type(code) is str and code in ERRORS else "camera_unavailable")
    return data


def video_bytes(rows, *, preview=False):
    """Uniformly sample the real presentation clock. No synthetic interpolation of pixels."""
    if any(len(row.rgb) != lip_model.PATCH_BYTES for row in rows):
        raise ValueError("invalid_video")
    times = np.array([row.t for row in rows])
    n = min(lip_model.MAX_FRAMES, round((times[-1]-times[0])*30)+1)
    if n < 8:
        raise ValueError("too_short")
    centers = (times[1:] + times[:-1]) / 2
    # A fixed grid preserves the beginning of a growing preview. The final
    # pass includes both observed endpoints, even for an irregular camera.
    grid = times[0] + np.arange(n) / 30 if preview else np.linspace(times[0], times[-1], n)
    indices = np.searchsorted(centers, grid)
    return b"".join(rows[i].rgb for i in indices)


def _environment():
    return {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1", "OMP_NUM_THREADS": "4", "PYTHONDONTWRITEBYTECODE": "1"}


def model_items(raw):
    result = json.loads(raw, object_pairs_hook=_unique_object)
    items = result.get("items") if type(result) is dict else None
    if type(items) is not list or len(items) > 3 or any(
        not valid_prose(text, 260) or not text.isprintable() for text in items
    ):
        raise ValueError("model_unavailable")
    return list(dict.fromkeys(compose(s.strip()) for s in items))


class Segments:
    """Keep a single camera session alive across pauses, noise and short tracking gaps."""
    def __init__(self, push, emit):
        self.push = push
        self.emit = emit
        self.current = Utterance()
        self.last_decode = -1.
        self.accepted = 0
        self.skipped = False

    def flush(self):
        prior, self.current = self.current, Utterance()
        if prior.started is None:
            return
        try:
            rows = prior.finish()
            # Very brief lip adjustments are not utterances. In particular,
            # never pass fewer than eight model slots down the worker pipe.
            if rows[-1].t - rows[0].t < .30:
                raise ValueError("too_short")
        except ValueError as exc:
            if str(exc) not in ("no_motion", "too_short"):
                raise
            self.skipped = True
            self.emit("hint", "waiting")
            return
        self.push(rows, final=True)
        self.accepted += 1

    def tick(self, timestamp):
        # A detection gap is a hard boundary for the Korean decoder. The
        # native tracker alone decides whether the old face can be recovered.
        rows = self.current.rows
        if rows and type(timestamp) in (int, float) and timestamp - rows[-1].t > MAX_GAP:
            self.flush()

    def add(self, sample):
        self.tick(sample.t)
        current = self.current
        if current.add(sample):
            self.flush()
        elif (current.started is not None and sample.t - current.started >= .36
              and sample.t - self.last_decode >= .46 and len(current.rows) >= 8
              and sample.t - current.last_motion < .24):
            self.last_decode = sample.t
            self.push(current.rows.copy(), final=False)

    def finish(self):
        hint = self.current.hint if not self.current.rows else "no_motion"
        self.flush()
        if not self.accepted:
            raise ValueError("too_short" if self.skipped else hint)


class Take:
    """Worker lifetime and cancellation are private to one local editor."""
    def __init__(self, emit, *, personal_only=False):
        self.personal_only = personal_only
        self.emit = emit
        self.cancelled = Event()
        self.finishing = Event()
        self.closed = Event()
        self.lock = Lock()
        self.process = None

    def start(self):
        Thread(target=self._run, name="Skydive silent input", daemon=True).start()

    def _kill(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass

    def stop(self):
        self.cancelled.set()
        self._kill()

    def finish(self):
        self.finishing.set()

    def _spawn(self, args):
        with self.lock:
            if self.cancelled.is_set():
                raise ValueError("cancelled")
            self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, env=_environment(), close_fds=True)
            return self.process

    def _release(self, child):
        self._kill()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            # Camera drivers can finish asynchronously during device loss.
            Thread(target=child.wait, daemon=True, name="Skydive camera cleanup").start()
        for f in (child.stdin, child.stdout):
            if f:
                f.close()
        with self.lock:
            self.process = None

    def collect(self, rgb, *, test_video=None, stream=None):
        # Only the local integration test passes a path. No IPC operation accepts one.
        source = ["--video", str(test_video)] if test_video else ["--capture", "30" if stream else "12"]
        if not BINARY.is_file():
            raise ValueError("camera_setup")
        modes = ["--continuous", "--rgb"] if stream else ["--rgb"] if rgb else []
        child = self._spawn([BINARY, *source, *modes])
        self._started = False
        utterance = Utterance()
        last_preview = -1.
        segments = Segments(stream, self.emit) if stream else None
        expired, completed = Event(), Event()

        def limit():
            if not completed.wait(90 if test_video else 50):
                expired.set()
                self._kill()

        guard = Thread(target=limit, daemon=True)
        guard.start()
        try:
            while not self.cancelled.is_set():
                raw = child.stdout.readline(LINE_LIMIT+1)
                if expired.is_set():
                    raise ValueError("capture_timeout")
                try:
                    data = packet(raw)
                except ValueError as exc:
                    if segments and str(exc) == "face_changed" and (segments.accepted or segments.current.started is not None):
                        self.emit("lost", None)
                        break
                    raise
                kind = data.get("event")
                if kind == "ready" and not self._started:
                    self._started = True
                    self.emit("align", None)
                    continue
                if not self._started:
                    raise ValueError("camera_unavailable")
                if kind == "end" or self.finishing.is_set():
                    break
                if kind == "gap":
                    reason = data.get("reason")
                    if reason not in ("no_face", "face_too_small", "face_angle", "landmarks_unavailable",
                                      "multiple_faces", "face_changed"):
                        raise ValueError("invalid_landmarks")
                    if segments:
                        segments.tick(data.get("t"))
                        utterance = segments.current
                    utterance.gap(data.get("t"), reason)
                    if monotonic()-last_preview >= .16:
                        last_preview = monotonic()
                        self.emit("hint", reason)
                    continue
                if kind != "frame":
                    raise ValueError("invalid_landmarks")
                crop = base64.b64decode(data["rgb"], validate=True) if rgb else b""
                if rgb and len(crop) != lip_model.PATCH_BYTES:
                    raise ValueError("invalid_video")
                sample = frame(data, crop)
                if segments:
                    segments.add(sample)
                    utterance = segments.current
                elif utterance.add(sample):
                    break
                if monotonic()-last_preview >= .10:
                    last_preview = monotonic()
                    self.emit("moving" if utterance.started is not None else "face", sample.outline)
            if self.cancelled.is_set():
                raise ValueError("cancelled")
            if not segments:
                return utterance.finish()
            segments.finish()
            return []
        finally:
            completed.set()
            guard.join()
            self._release(child)

    def predict(self, pixels):
        child = self._spawn([sys.executable, "-I", "-B", str(Path(lip_model.__file__).resolve()), "--decode"])
        try:
            raw, _ = child.communicate(pixels, timeout=35)
            if self.cancelled.is_set():
                raise ValueError("cancelled")
            if child.returncode or not raw or len(raw) > 16384:
                raise ValueError("model_unavailable")
            return model_items(raw)
        except subprocess.TimeoutExpired:
            raise ValueError("model_timeout") from None
        finally:
            self._release(child)

    def _run(self):
        try:
            rgb = not self.personal_only and lip_model.available()
            rows = self.collect(rgb)
            sample = signature(rows)
            self.emit("sample", (sample, rgb))
            if self.cancelled.is_set():
                return
            if rgb:
                pixels = video_bytes(rows)
                del rows
                words = self.predict(pixels)
                del pixels
            else:
                words = []
            if not self.cancelled.is_set():
                self.emit("result", words)
        except (ValueError, KeyError, OSError, TypeError, OverflowError, RecursionError, subprocess.SubprocessError) as exc:
            if not self.cancelled.is_set():
                code = str(exc)
                self.emit("error", code if code in ERRORS else "camera_unavailable")
        finally:
            self.closed.set()
