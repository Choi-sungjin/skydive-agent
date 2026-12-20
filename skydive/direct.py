"""Prepare contiguous, silent H.264 or ordered RGB input from a selected window."""
import os
import shutil
from threading import Thread
import subprocess
from time import monotonic

from . import rolling
from .video import WindowVideo, availability, _recent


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


def encode(pixels, width, height, fps, *, frames=None):
    """Pipe raw BGRA directly into an fMP4. Never touch a clipboard or video file."""
    count = 3 * fps if frames is None else frames
    if type(count) is not int or not 2 <= count <= 3 * fps or len(pixels) != width * height * 4 * count:
        raise RuntimeError("incomplete_video")
    args = [encoder(), "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "bgra",
            "-s", f"{width}x{height}", "-r", str(fps), "-i", "pipe:0", "-an",
            "-map_metadata", "-1", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-maxrate", "2800k", "-bufsize", "2800k", "-pix_fmt", "yuv420p", "-g", str(min(count, fps)),
            *(["-tune", "zerolatency"] if frames is not None else []),
            "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]
    try:
        # On macOS a blocking write inside communicate() can outlive its
        # timeout when encoder output and raw input pipes are full at once.
        # Drain the output independently and close both ends even on timeout.
        read_fd,write_fd=os.pipe()
        complete=[]
        def feed():
            try:
                with os.fdopen(write_fd,"wb",buffering=0) as channel:
                    view=memoryview(pixels)
                    while view:
                        written=channel.write(view)
                        if not written:
                            return
                        view=view[written:]
                    complete.append(True)
            except OSError:
                return
        writer=Thread(target=feed,daemon=True,name="Skydive encoder input")
        writer.start()
        try:
            out = subprocess.run(args, stdin=read_fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=8, check=True).stdout
        finally:
            os.close(read_fd)
            writer.join(timeout=1)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("video_encode_failed") from None
    if out[4:8] != b"ftyp" or b"mdat" not in out or not 0 < len(out) <= 2_000_000:
        raise RuntimeError("invalid_video")
    if not complete:
        raise RuntimeError("video_encode_failed")
    return out


class DirectVideo:
    """A single rolling window. Never mix frames across targets or persist input bytes."""
    def __init__(self, stopped, *, sequence=False, realtime=False, preview=None):
        self.sequence = sequence
        self.realtime = realtime
        self.preview = preview
        self.stopped = stopped
        self.stream = None
        self.target = None
        self.clips = 0
        self.frames = 0
        self.captured = 0.0
        self.metadata = None
        self.dropped_frames = 0
        self._grid = None
        self._last = 0
        self._since = 0.0
        self._pending_drops = 0

    def mark_action(self):
        """Seal the pre-action interval, including samples still in the native pipe."""
        if self.realtime:
            self._since = monotonic()
            self._grid = None

    def close(self):
        if self.stream:
            self.stream.close()
            if self.realtime:
                skipped = max(0, self.stream.count - self._last)
                self.dropped_frames += skipped
                self._pending_drops += skipped
        self.target = self.stream = self.metadata = None
        self._grid = None
        self._last = 0
        self._since = 0.0

    def read(self, app, *, pid=None, document=None, window=None, fresh=False):
        if self.stopped.is_set():
            raise RuntimeError("cancelled")
        target = (app, pid, document, window)
        if target != self.target or self.stream.done.is_set():
            self.close()
            options = {"sequence":True} if self.sequence else {"hd":True}
            if self.realtime:
                options["realtime"] = True
                if self.preview is not None:
                    options["preview"] = self.preview
            self.stream = WindowVideo(app, browser_pid=pid, document=document, window=window, **options)
            self.stream.start(self.stopped)
            self.target = target
        return self._read(app, fresh)

    def motion(self):
        """Inspect the already-bound stream without allocating a second subscription."""
        stream = self.stream
        if not self.realtime or stream is None or stream.done.is_set():
            raise RuntimeError("stream_stopped")
        with stream.changed:
            recent = _recent(stream.samples, self._last, self._since, stream.fps, monotonic())
            if not recent or not self._grid:
                return 0.
            return rolling.motion(self._grid, rolling.sample(recent[-1].pixels))

    def poll(self, turn):
        """Return a fresh pair or segment from the same live target, without reopening it."""
        if not self.realtime or not self.target or self.stream is None or self.stream.done.is_set():
            raise RuntimeError("stream_stopped")
        if turn.is_set():
            raise RuntimeError("interrupted")
        return self._read(self.target[0], False, turn)

    def _read(self, app, fresh, turn=None):
        stream = self.stream
        if self.realtime:
            if turn is None:
                self.metadata = None
            if fresh:
                self.mark_action()
            if turn is None:
                segment = stream.latest(self._last, self.stopped, since=self._since)
            else:
                segment = stream.latest(self._last, turn, since=self._since, blocking=False)
                if segment is None:
                    return None
            pixels, first, end = segment.pixels, segment.first, segment.last
            count = end - first + 1
            if (not 2 <= count <= stream.frames or first <= self._last
                    or segment.started <= self._since or segment.ended <= segment.started):
                raise RuntimeError("incomplete_video")
            self.captured = segment.ended
            self._grid = segment.grid
        else:
            start = stream.count + (stream.frames // 2 if fresh else 0)
            pixels, end = stream.clip(start, self.stopped)
            count = stream.frames
            first = end - count + 1
            self.captured = monotonic()
        if self.stopped.is_set() or stream.done.is_set():
            raise RuntimeError("stream_stopped")
        if self.sequence:
            if pixels.shape != (count, stream.height, stream.width, 3):
                raise RuntimeError("incomplete_video")
            data = pixels
        elif self.realtime:
            data = encode(pixels, stream.width, stream.height, stream.fps, frames=count)
        else:
            data = encode(pixels, stream.width, stream.height, stream.fps)
        if self.stopped.is_set() or stream.done.is_set():
            raise RuntimeError("stream_stopped")
        meta = dict(app=app, frames=count, fps=stream.fps, first_frame=first, last_frame=end,
                    mime="image/jpeg" if self.sequence else "video/mp4",
                    bytes=data.nbytes if self.sequence else len(data), width=stream.width, height=stream.height)
        if self.realtime:
            age = monotonic() - segment.ended
            if segment.started <= self._since or age > 1:
                raise RuntimeError("stale_video")
            dropped = first - self._last - 1
            self.dropped_frames += dropped
            meta.update(realtime=True, measured_fps=round((count - 1) / (segment.ended - segment.started), 2),
                        duration_ms=round(1000 * count / stream.fps), age_ms=max(0, round(1000 * age)),
                        held_frames=segment.held, dropped_frames=self._pending_drops + dropped,
                        total_dropped_frames=self.dropped_frames)
            self._pending_drops = 0
            self._last = end
        if turn is not None and turn.is_set():
            raise RuntimeError("interrupted")
        self.clips += 1
        self.frames += count
        if turn is not None:
            return data, meta
        self.metadata = meta
        return data
