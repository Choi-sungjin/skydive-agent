"""Launcher tests use a private runtime, no real desktop or global registration."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skydive import ipc, shortcuts, startup


class PrivateRuntime(TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, XDG_RUNTIME_DIR=temp.name, HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.messages = []

    def start_server(self):
        def handle(message):
            self.messages.append(message)
            return {"ok": message == {"op": "show"}}
        server = ipc.Server(handle).start()
        self.addCleanup(server.close)
        return server


class StartupTests(PrivateRuntime):
    def setUp(self):
        super().setUp()
        native = patch.object(startup.subprocess, "run")
        self.build = native.start()
        self.addCleanup(native.stop)
        platform = patch.object(startup.sys, "platform", "darwin")
        platform.start()
        self.addCleanup(platform.stop)

    def test_reopen_owner_never_builds_or_starts_second_worker(self):
        self.start_server()
        for _ in range(3):
            self.assertEqual(startup.launch(self.fail), 0)
        self.assertEqual(self.messages, [{"op": "show"}] * 3)
        self.build.assert_not_called()

    def test_concurrent_cold_starts_wait_for_single_owner(self):
        building = Event()
        release = Event()
        shown = Event()

        def start():
            building.set()
            self.assertTrue(release.wait(5))
            self.start_server()
            self.assertTrue(shown.wait(5))
            return 0

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(startup.launch, start)
            self.assertTrue(building.wait(5))
            second = pool.submit(startup.launch, self.fail, 4)
            release.set()
            try:
                self.assertEqual(second.result(timeout=6), 0)
            finally:
                shown.set()
            self.assertEqual(first.result(timeout=6), 0)
        self.build.assert_called_once()
        self.assertEqual(self.messages, [{"op": "show"}])

    def test_crashed_owner_with_stale_socket_can_restart(self):
        path = ipc.directory() / "desk.sock"
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(path))
            path.chmod(0o600)
        def start():
            self.start_server()
            return 0

        self.assertEqual(startup.launch(start), 0)
        self.assertTrue(ipc.request({"op": "show"})["ok"])
        self.build.assert_called_once()

    def test_held_desk_lock_and_invalid_launcher_lock_are_not_replaced(self):
        lock = ipc.exclusive_lock(ipc.directory() / "desk.lock")
        try:
            with patch("sys.stderr"):
                self.assertEqual(startup.launch(self.fail, timeout=0), 1)
        finally:
            os.close(lock)
        unsafe = ipc.directory() / "launcher.lock"
        unsafe.chmod(0o666)
        with self.assertRaises(OSError):
            startup.launch(self.fail, timeout=0)
        self.build.assert_not_called()

    def test_failed_build_releases_launcher_lock(self):
        self.build.side_effect = OSError
        with self.assertRaises(OSError):
            startup.launch(self.fail)
        self.build.side_effect = None
        self.assertEqual(startup.launch(lambda: 12, timeout=0), 12)


class ShortcutTests(PrivateRuntime):
    def test_off_and_alternate_persist_but_do_not_inject_keys(self):
        self.assertEqual(shortcuts.load(), "default")
        self.assertFalse((self.root / ".config").exists())
        for preset in ("alternate", "off", "default"):
            self.assertTrue(shortcuts.save(preset))
            self.assertEqual(shortcuts.load(), preset)
        for bad in ([], None, "other", "off\n", "Space"):
            self.assertFalse(shortcuts.save(bad))
        self.assertEqual(shortcuts.load(), "default")

    def test_only_advertise_successful_registrations(self):
        stop = shortcuts.hint("alternate", False, True)
        self.assertIn("⌃⌥⇧F12", stop)
        self.assertNotIn("Space", stop)
        summon = shortcuts.hint("default", True, False)
        self.assertIn("⌃⇧Space", summon)
        self.assertNotIn("F12", summon)
        self.assertIn("Esc", summon)
        self.assertIn("끔", shortcuts.hint("off", True, True))
        self.assertNotIn("⌃", shortcuts.hint("off", True, True))

    def test_tampered_preferences_fail_closed(self):
        folder = self.root / ".config/skydive-agent"
        folder.mkdir(parents=True)
        sentry = self.root / "other"
        sentry.write_text("default")
        (folder / "hotkeys").symlink_to(sentry)
        self.assertEqual(shortcuts.load(), "off")
        self.assertFalse(shortcuts.save("alternate"))
        self.assertEqual(sentry.read_text(), "default")


@skipUnless(sys.platform == "darwin" and shutil.which("xcrun"), "macOS build tools required")
class NativeLauncherTests(PrivateRuntime):
    def test_installer_refuses_foreign_application_or_link(self):
        from integrations.macos import install_launcher as installer
        for target in ("directory", "link"):
            folder = self.root / target
            folder.mkdir()
            app = folder / installer.NAME
            if target == "directory":
                app.mkdir()
                (app / "custom").touch()
            else:
                app.symlink_to(self.root)
            with patch.object(subprocess, "run", side_effect=AssertionError), self.assertRaises(SystemExit):
                installer.install(folder)
            self.assertTrue(app.is_symlink() or (app / "custom").exists())

    def test_bundled_cold_start_uses_terminal_and_quoted_path(self):
        from integrations.macos import install_launcher as installer
        import shlex
        unusual = self.root / "한 글 ' $(false); *"
        script = installer.terminal_script(unusual).decode()
        self.assertEqual(shlex.split(script.splitlines()[-1]), ["exec", str(unusual / "Skydive.command")])

    def test_signed_install_upgrade_and_repeated_native_reveal(self):
        from integrations.macos import install_launcher as installer
        folder = self.root / "앱 폴더"
        app = installer.install(folder)
        self.assertTrue(installer.generated(app))
        entry = app / "Contents/Resources/Skydive.command"
        self.assertEqual(entry.read_bytes(), installer.terminal_script(installer.ROOT))
        self.assertTrue(os.access(entry, os.X_OK))
        self.assertEqual(installer.install(folder), app)
        binary = [app / "Contents/MacOS/Skydive", "--show-only"]
        self.assertEqual(subprocess.run(binary, timeout=5).returncode, 1)
        server = self.start_server()
        for _ in range(3):
            subprocess.run(binary, timeout=5, check=True)
        server.path.chmod(0o666)
        self.assertEqual(subprocess.run(binary, timeout=5).returncode, 1)
        self.assertEqual(self.messages, [{"op": "show"}] * 3)
        # Extra files are never removed by a subsequent install.
        extra = app / "Contents/custom"
        extra.touch()
        with self.assertRaises(SystemExit):
            installer.install(folder)
        self.assertTrue(extra.exists())
