"""Run with unittest. Only the opt-in smoke test opens local test documents."""
import base64
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from skydive import artifacts
from skydive.artifacts import Workspace
from skydive.cleanup import cleanup_test_results


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ws = Workspace(self.root)
        fake = patch("skydive.artifacts._native", return_value={"ok": True, "verified": True})
        self.native = fake.start()
        self.addCleanup(fake.stop)

    def test_file_is_private_and_refocus_uses_only_latest_document(self):
        first = self.ws.write_note("첫째 메모\n내용")
        self.assertTrue(first["ok"])
        self.assertRegex(first["file"], r"^Skydive-[0-9a-f]{8}\.txt$")
        note = self.ws.files["note"]
        self.assertEqual(note.name, first["file"])
        self.assertEqual(note.stat().st_mode & 0o777, 0o600)
        self.assertEqual(note.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(note.parent.parent, self.root)
        self.ws.write_note("새 문서")
        self.assertNotEqual(note, self.ws.files["note"])
        self.assertEqual(note.read_text(encoding="utf-8"), "첫째 메모\n내용")
        for action, app in (("focus", "editor"), ("verify", "editor"), ("reveal", "finder")):
            result = getattr(self.ws, action)("note")
            self.assertEqual(result["app"], app)
            self.native.assert_called_with(action, folder=self.ws.directory.name,
                                           file=self.ws.files["note"].name, text="새 문서")

    def test_pending_voice_update_can_abort_after_render_before_writing(self):
        self.native.return_value=dict(ok=True,pdf=base64.b64encode(b"%PDF-1.4\n").decode())
        def interrupt():
            raise ValueError("interrupted")
        self.ws.before_write=interrupt
        with self.assertRaisesRegex(ValueError,"interrupted"):
            self.ws.make_pdf("stale")
        self.native.assert_called_once_with("render",text="stale")
        self.assertFalse(self.ws.files)
        self.assertFalse(list(self.ws.directory.iterdir()))

    def test_changed_files_and_links_are_never_reopened(self):
        for mode in ("edit", "replace", "symlink", "hardlink", "public", "missing"):
            with self.subTest(mode=mode):
                self.ws.write_note("original")
                path = self.ws.files["note"]
                alt = path.with_suffix(".other")
                if mode == "edit":
                    path.write_text("changed")
                elif mode == "replace":
                    path.rename(alt)
                    path.write_text("original")
                    path.chmod(0o600)
                elif mode == "symlink":
                    path.rename(alt)
                    path.symlink_to(alt)
                elif mode == "hardlink":
                    os.link(path, alt)
                elif mode == "public":
                    path.chmod(0o644)
                else:
                    path.unlink()
                self.native.reset_mock()
                for action in (self.ws.verify, self.ws.focus, self.ws.reveal):
                    self.assertEqual(action("note")["error"], "artifact_changed")
                self.native.assert_not_called()

    def test_refuses_unsafe_mission_folder(self):
        folder = self.root / "missions"
        folder.mkdir(mode=0o700)
        link = self.root / "link"
        link.symlink_to(folder, target_is_directory=True)
        with self.assertRaises(OSError):
            Workspace(link)
        folder.chmod(0o755)
        with self.assertRaises(OSError):
            Workspace(folder)

    def test_collision_does_not_replace_existing_file(self):
        with patch("skydive.artifacts.secrets.token_hex", return_value="01234567"):
            self.assertTrue(self.ws.write_note("first")["ok"])
            self.assertFalse(self.ws.write_note("second")["ok"])
        self.assertEqual(self.ws.files["note"].read_text(), "first")

    def test_rejects_invalid_input_and_unowned_kinds(self):
        for bad in (None, "", " ", "a\x00b", "\x1b[0m", "x" * (artifacts.MAX_TEXT + 1)):
            self.assertFalse(self.ws.write_note(bad)["ok"])
            self.assertFalse(self.ws.make_pdf(bad)["ok"])
        for kind in ("note", "pdf", "../other", "/tmp", [], None):
            self.assertFalse(self.ws.focus(kind)["ok"])
        self.native.assert_not_called()
        self.assertEqual(self.ws.files, {})

    def test_render_and_window_failures_are_distinct(self):
        self.native.return_value = {"ok": False, "error": "pdf_content_mismatch"}
        self.assertEqual(self.ws.make_pdf("test")["error"], "pdf_content_mismatch")
        self.assertEqual(self.ws.files, {})
        self.native.side_effect = [
            {"ok": True, "pdf": base64.b64encode(b"%PDF-1.4\n").decode()},
            {"ok": False, "error": "document_unverified"},
        ]
        self.assertEqual(self.ws.make_pdf("test")["error"], "document_unverified")
        self.assertTrue(self.ws.files["pdf"].is_file())


@unittest.skipUnless(artifacts.HOST.is_file(), "build the macOS artifact helper first")
class PDFTests(unittest.TestCase):
    def test_native_pdfkit_round_trip(self):
        for text, minimum in [("한글 제목\n\n128 + 37 = 165  ⚡️", 1),
                              ("Local report\n" + "확인한 결과와 다음 단계\n" * 125, 2)]:
            result = artifacts._native("render", text=text)
            self.assertTrue(result["ok"], result.get("error"))
            self.assertGreaterEqual(result["pages"], minimum)
            self.assertTrue(base64.b64decode(result["pdf"]).startswith(b"%PDF-"))

    def test_helper_rejects_arbitrary_paths_before_opening_apps(self):
        result = artifacts._native("focus", text="test", folder="..", file="unowned.txt")
        self.assertEqual(result.get("error"), "invalid_artifact_path")

    @unittest.skipUnless(os.environ.get("SKYDIVE_LIVE_ARTIFACTS") == "1", "requires visible macOS desktop")
    def test_live_documents(self):
        with cleanup_test_results() as windows:
            ws = Workspace()
            sample = "Skydive 작업 확인\n계산기 테스트 128 + 37 = 165"
            for kind, create in [("note", ws.write_note), ("pdf", ws.make_pdf)]:
                receipt = create(sample)
                self.assertTrue(receipt.get("verified"), receipt)
                selection = ws.reveal(kind)
                self.assertTrue(selection.get("selected"), selection)
                self.assertTrue(ws.focus(kind).get("verified"))
                self.assertTrue(ws.verify(kind).get("verified"))
        self.assertTrue(windows["ok"], windows)
