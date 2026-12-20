"""Exercise the AVFoundation helper without opening a camera or microphone."""
import base64
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / ".build/lip-capture"


class CameraContract(TestCase):
    def test_video_only_permission(self):
        with (ROOT / "integrations/macos/LipCapture-Info.plist").open("rb") as f:
            settings = plistlib.load(f)
        self.assertTrue(settings["NSCameraUsageDescription"])
        self.assertNotIn("NSMicrophoneUsageDescription", settings)
        self.assertNotIn("NSSpeechRecognitionUsageDescription", settings)


@skipUnless(sys.platform == "darwin" and HELPER.is_file(), "Build lip-capture on macOS")
class CaptureHelperTests(TestCase):
    def packets(self, *args):
        proc = subprocess.run([HELPER, *args], stdin=subprocess.DEVNULL,
                              capture_output=True, check=True, timeout=15)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_rejects_bad_options_and_nonlocal_sources(self):
        for args in (("--unknown",), ("--status", "--rgb"), ("--video", "relative.mp4"),
                     ("--video", "https://example.com/clip.mp4"), ("--video", "/dev/null")):
            self.assertEqual(self.packets(*args), [
                {"ok": False, "event": "error", "error": "invalid_input"}])

    def test_mouth_pixels_never_go_to_a_file(self):
        # All arguments refer to test-video mode. No path can request camera access.
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            with output.open("wb") as handle:
                subprocess.run([HELPER, "--video", "/no-such-test.mp4", "--rgb"],
                               stdin=subprocess.DEVNULL, stdout=handle, check=True, timeout=10)
            self.assertEqual(json.loads(output.read_bytes()),
                             {"ok": False, "event": "error", "error": "pipe_required"})

    @skipUnless(shutil.which("ffmpeg"), "FFmpeg required to generate a black test clip")
    def test_blank_60fps_video_emits_only_gaps_at_most_30hz(self):
        with TemporaryDirectory() as tmp:
            clip = Path(tmp) / "no-face.mp4"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                            "-i", "color=black:size=320x240:rate=60:duration=0.5",
                            "-an", "-c:v", "libx264", str(clip)], timeout=15, check=True)
            alias = Path(tmp) / "not-the-source.mp4"
            alias.symlink_to(clip)
            self.assertEqual(self.packets("--video", alias)[0]["error"], "invalid_input")
            rows = self.packets("--video", clip, "--rgb")
            self.assertEqual(rows[0], {"ok": True, "event": "ready"})
            self.assertEqual(rows[-1], {"ok": False, "event": "error", "error": "no_face"})
            gaps = rows[1:-1]
            self.assertTrue(14 <= len(gaps) <= 16)
            prior = -1.
            for row in gaps:
                self.assertEqual(set(row), {"event", "ok", "reason", "t"})
                self.assertEqual((row["event"], row["reason"]), ("gap", "no_face"))
                self.assertGreater(row["t"], prior)
                prior = row["t"]


def verify_public_clip(clip):
    """Explicit local verification of a licensed public talking-face test video."""
    from skydive.lipreading import frame, validate

    results = []
    for mode in ([], ["--rgb"]):
        timeline = []
        with subprocess.Popen([HELPER, "--video", str(clip), *mode], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                assert json.loads(proc.stdout.readline()) == {"event": "ready", "ok": True}
                for raw in proc.stdout:
                    item = json.loads(raw)
                    if item["event"] == "gap":
                        assert "rgb" not in item
                        continue
                    if item["event"] != "frame":
                        assert item == {"event": "end", "ok": True}
                        break
                    pixels = base64.b64decode(item["rgb"], validate=True) if mode else b""
                    assert ("rgb" in item) == bool(mode)
                    if mode:
                        assert len(pixels) == 224 * 224 * 3 and len(set(pixels)) > 1
                    for contour in ("outer", "inner"):
                        ring = item[contour]
                        assert len(ring) == 12 and ring[6][0] > ring[0][0]
                        assert all(ring[i][1] <= ring[12-i][1] for i in range(1, 6))
                    timeline.append(frame(item))
                else:
                    raise AssertionError("missing end")
                assert proc.wait(5) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(5)
        validate(timeline)
        results.append([s.t for s in timeline])
    assert results[0] == results[1]
    return len(results[0])


if __name__ == "__main__":
    # This is a local-only test path, separate from unittest discovery.
    sys.path.insert(0, str(ROOT))
    if len(sys.argv) < 2:
        raise SystemExit("Supply the path of a public video fixture.")
    counts = [verify_public_clip(Path(name).resolve(strict=True)) for name in sys.argv[1:]]
    print("verified", len(counts), "clips and", sum(counts), "lip crops")
