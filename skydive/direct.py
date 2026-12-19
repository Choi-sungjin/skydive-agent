"""Send contiguous, silent H.264 window video to the selected Helium ACP session."""
import shutil
import subprocess
from time import monotonic

from .video import WindowVideo, availability


def encoder():
    path = shutil.which("ffmpeg", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")
    if not path:
        raise RuntimeError("ffmpeg_required")
    return path


def ready():
    try:
        encoder()
    except RuntimeError:
        return "ffmpeg_required"
    checked = availability(hd=True)
    if not checked.get("ok") or not checked.get("permission"):
        return checked.get("error") or "screen_recording_permission_required"
    if (checked.get("width"), checked.get("height"), checked.get("fps"), checked.get("format")) != (1024, 640, 6, "BGRA"):
        return "build_native_first"
    return None


def encode(pixels, width, height, fps):
    """Pipe raw BGRA directly into an fMP4. Never touch a clipboard or video file."""
    if len(pixels) != width * height * 4 * 3 * fps:
        raise RuntimeError("incomplete_video")
    args = [encoder(), "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "bgra",
            "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0", "-an",
            "-map_metadata", "-1", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-maxrate", "2800k", "-bufsize", "2800k", "-pix_fmt", "yuv420p", "-g", str(fps),
            "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]
    try:
        out = subprocess.run(args, input=pixels, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=8, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("video_encode_failed") from None
    if out[4:8] != b"ftyp" or b"mdat" not in out or not 0 < len(out) <= 2_000_000:
        raise RuntimeError("invalid_video")
    return out


class DirectVideo:
    """A single rolling window. Never mix frames across targets or persist input bytes."""
    def __init__(self, stopped, *, sequence=False):
        self.sequence = sequence
        self.stopped = stopped
        self.stream = None
        self.target = None
        self.clips = 0
        self.frames = 0
        self.captured = 0.0
        self.metadata = None

    def close(self):
        if self.stream:
            self.stream.close()
        self.target = self.stream = self.metadata = None

    def read(self, app, *, pid=None, document=None, window=None, fresh=False):
        if self.stopped.is_set():
            raise RuntimeError("cancelled")
        target = (app, pid, document, window)
        if target != self.target or self.stream.done.is_set():
            self.close()
            options = {"sequence":True} if self.sequence else {"hd":True}
            self.stream = WindowVideo(app, browser_pid=pid, document=document, window=window, **options)
            self.stream.start(self.stopped)
            self.target = target
        stream = self.stream
        start = stream.count + (stream.frames // 2 if fresh else 0)
        pixels, end = stream.clip(start, self.stopped)
        self.captured = monotonic()
        if self.stopped.is_set() or stream.done.is_set():
            raise RuntimeError("stream_stopped")
        if self.sequence:
            if pixels.shape != (stream.frames, stream.height, stream.width, 3):
                raise RuntimeError("incomplete_video")
            data = pixels
        else:
            data = encode(pixels, stream.width, stream.height, stream.fps)
        if self.stopped.is_set() or stream.done.is_set():
            raise RuntimeError("stream_stopped")
        self.clips += 1
        self.frames += stream.frames
        self.metadata = dict(app=app, frames=stream.frames, fps=stream.fps,
                             first_frame=end-stream.frames+1, last_frame=end, mime="image/jpeg" if self.sequence else "video/mp4",
                             bytes=data.nbytes if self.sequence else len(data), width=stream.width, height=stream.height)
        return data
