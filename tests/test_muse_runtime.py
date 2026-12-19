"""No runtime, network or existing configuration. Only fake children and a temporary HOME."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import call, patch

from skydive import muse_runtime as runtime


class MuseRuntimeTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.env = stack.enter_context(patch.dict("os.environ", {"HOME": str(root)}, clear=True))
        self.config = root / ".config/skydive-agent/muse-port"
        self.config.parent.mkdir(parents=True)
        self.binary = root / ".build/muse-ollama/ollama"
        self.binary.parent.mkdir(parents=True)
        self.binary.touch(mode=0o700)
        stack.enter_context(patch.object(runtime, "BINARY", self.binary))
        stack.enter_context(patch.object(runtime, "_owned", None))
        stack.enter_context(patch.object(runtime, "_origin", None))
        self.connect = stack.enter_context(patch.object(runtime, "HTTPConnection"))
        self.spawn = stack.enter_context(patch.object(runtime.subprocess, "Popen"))
        self.proc = self.spawn.return_value
        self.proc.pid = 8765432
        self.proc.returncode = None
        self.proc.poll.return_value = None
        self.group = stack.enter_context(patch.object(runtime.os, "getpgid", return_value=self.proc.pid))
        self.session = stack.enter_context(patch.object(runtime.os, "getsid", return_value=self.proc.pid))
        self.app_group = stack.enter_context(patch.object(runtime.os, "getpgrp", return_value=1234567))
        self.signal = stack.enter_context(patch.object(runtime.os, "killpg", side_effect=[None, ProcessLookupError()]))
        self.sleep = stack.enter_context(patch.object(runtime, "sleep"))
        self.conn = self.connect.return_value
        self.reply = self.conn.getresponse.return_value
        self.reply.status = 200
        self.reply.read.return_value = b'{"version":"0.40.25-rc0"}'
        self.addCleanup(runtime.shutdown)

    def test_default_port_does_not_touch_any_server(self):
        self.assertEqual(runtime.ensure(), 11434)
        self.config.write_text("11443\n")
        self.env["SKYDIVE_MUSE_PORT"] = "11434"
        self.assertEqual(runtime.ensure(), 11434)
        runtime.shutdown()
        self.connect.assert_not_called()
        self.spawn.assert_not_called()
        self.signal.assert_not_called()

    def test_explicit_config_reuses_existing_server_and_never_adopts_its_pid(self):
        self.config.write_text("11443\n")
        self.binary.unlink()  # Reuse needs no installed executable.
        self.assertEqual(runtime.ensure(), 11443)
        self.connect.assert_called_once_with("127.0.0.1", 11443, timeout=.5)
        self.conn.request.assert_called_once_with("GET", "/api/version", headers={"Connection": "close"})
        self.conn.close.assert_called_once()
        self.assertIsNone(runtime._owned)
        runtime.shutdown()
        self.spawn.assert_not_called()
        self.proc.terminate.assert_not_called()
        self.proc.kill.assert_not_called()
        self.signal.assert_not_called()

    def test_invalid_or_indirect_port_configuration_never_probes(self):
        for value in ("", "11444", "11443/path", "http://127.0.0.1:11443", "11443\n11434"):
            self.config.write_text(value)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "invalid_ollama_port"):
                runtime.ensure()
        self.config.unlink()
        self.config.symlink_to(self.binary)
        with self.assertRaisesRegex(ValueError, "invalid_ollama_port"):
            runtime.ensure()
        self.env["SKYDIVE_MUSE_PORT"] = "other"
        with self.assertRaisesRegex(ValueError, "invalid_ollama_port"):
            runtime.ensure()
        self.connect.assert_not_called()
        self.spawn.assert_not_called()

    def test_unresponsive_or_unrelated_service_is_not_replaced(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        for code, data in [(302, b'{"version":"0.40.25"}'), (200, b'not json'), (200, b'{}'),
                           (200, b'{"version": "not a version"}'), (200, b"x" * 513)]:
            self.reply.status = code
            self.reply.read.return_value = data
            with self.subTest(code=code, data=data[:30]), self.assertRaisesRegex(ValueError, "ollama_unavailable"):
                runtime.ensure()
        self.conn.connect.side_effect = TimeoutError
        with self.assertRaisesRegex(ValueError, "ollama_unavailable"):
            runtime.ensure()
        self.spawn.assert_not_called()

    def test_concurrent_boot_and_idempotent_owned_cleanup(self):
        self.env.update(SKYDIVE_MUSE_PORT="11443", OLLAMA_HOST="remote", ANTHROPIC_API_KEY="dummy")
        self.conn.connect.side_effect = [ConnectionRefusedError(), None, None, None, None]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(runtime.ensure, [None] * 4)), [11443] * 4)
        self.spawn.assert_called_once()
        args, options = self.spawn.call_args
        self.assertEqual(args, ([str(self.binary), "serve"],))
        self.assertEqual(options["cwd"], self.binary.parent)
        self.assertIs(options["start_new_session"], True)
        settings = {k: v for k, v in options["env"].items() if k.startswith("OLLAMA_")}
        self.assertEqual(settings, dict(OLLAMA_HOST="127.0.0.1:11443", OLLAMA_NO_CLOUD="1",
                                        OLLAMA_NOPRUNE="1", OLLAMA_NUM_PARALLEL="1",
                                        OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_CONTEXT_LENGTH="8192",
                                        OLLAMA_KV_CACHE_POLICY="lean", OLLAMA_KV_CACHE_DISK_SIZE="0"))
        self.assertNotIn("ANTHROPIC_API_KEY", options["env"])
        for channel in ("stdin", "stdout", "stderr"):
            self.assertEqual(options[channel], subprocess.DEVNULL)
        self.assertIs(runtime._owned, self.proc)
        runtime.shutdown()
        runtime.shutdown()
        self.assertEqual(self.signal.call_args_list, [call(self.proc.pid, signal.SIGTERM), call(self.proc.pid, 0)])
        self.proc.terminate.assert_not_called()
        self.proc.wait.assert_called_once_with(timeout=1)
        self.proc.kill.assert_not_called()
        self.assertIsNone(runtime._owned)

    def test_no_missing_binary_fallback_or_download(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        self.conn.connect.side_effect = ConnectionRefusedError()
        self.binary.unlink()
        with self.assertRaisesRegex(ValueError, "ollama_unavailable"):
            runtime.ensure()
        self.spawn.assert_not_called()
        self.conn.request.assert_not_called()

    def test_cancel_before_and_during_boot(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(ValueError, "cancelled"):
            runtime.ensure(stop)
        self.connect.assert_not_called()
        stop.clear()
        self.conn.connect.side_effect = ConnectionRefusedError()
        self.spawn.side_effect = lambda *a, **kw: stop.set() or self.proc
        with self.assertRaisesRegex(ValueError, "cancelled"):
            runtime.ensure(stop)
        self.signal.assert_any_call(self.proc.pid, signal.SIGTERM)
        self.assertIsNone(runtime._owned)

    def test_start_timeout_reaps_unresponsive_child(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        self.conn.connect.side_effect = ConnectionRefusedError()
        self.proc.wait.side_effect = subprocess.TimeoutExpired("fake", 1)
        self.signal.side_effect = None
        with patch.object(runtime, "monotonic", side_effect=[0, 0, 0, runtime._START_TIMEOUT+1]), \
                self.assertRaisesRegex(ValueError, "provider_timeout"):
            runtime.ensure()
        self.signal.assert_any_call(self.proc.pid, signal.SIGTERM)
        self.signal.assert_called_with(self.proc.pid, signal.SIGKILL)
        self.assertEqual(self.sleep.call_count, 10)
        self.proc.wait.assert_called_once_with(timeout=1)
        self.assertIsNone(runtime._owned)

    def start_owned(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        self.conn.connect.side_effect = [ConnectionRefusedError(), None]
        self.assertEqual(runtime.ensure(), 11443)
        self.assertIs(runtime._owned, self.proc)

    def test_server_exits_first_and_runner_needs_group_kill_before_leader_reap(self):
        self.start_owned()
        signals = []

        def still_running(pgid, sig):
            self.assertEqual(pgid, self.proc.pid)
            self.proc.wait.assert_not_called()
            if sig == signal.SIGTERM:
                self.group.side_effect = ProcessLookupError()  # leader disappeared
            if sig:
                signals.append(sig)

        self.signal.side_effect = still_running
        runtime.shutdown()
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGKILL])
        self.proc.wait.assert_called_once_with(timeout=1)
        self.proc.kill.assert_not_called()
        self.proc.terminate.assert_not_called()
        self.assertIsNone(runtime._origin)

    def test_dead_leader_during_startup_does_not_drop_runner_ownership(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        self.conn.connect.side_effect = ConnectionRefusedError()
        self.group.side_effect = ProcessLookupError()
        self.proc.poll.return_value = self.proc.returncode = 1
        with self.assertRaisesRegex(ValueError, "ollama_unavailable"):
            runtime.ensure()
        self.signal.assert_any_call(self.proc.pid, signal.SIGTERM)
        self.assertIsNone(runtime._owned)

    def test_reused_pid_or_unrelated_group_receives_no_signal(self):
        self.start_owned()
        self.proc.returncode = 0  # original leader reaped, PID exists again
        runtime.shutdown()
        self.signal.assert_not_called()
        self.proc.returncode = None
        for probe in (self.group, self.session):
            self.start_owned()
            probe.return_value = 987654
            runtime.shutdown()
            self.signal.assert_not_called()
            probe.return_value = self.proc.pid
        self.start_owned()
        self.app_group.return_value = self.proc.pid
        runtime.shutdown()
        self.signal.assert_not_called()

    def test_inherited_child_handle_is_not_owned_by_a_fork(self):
        self.start_owned()
        with patch.object(runtime.os, "getpid", return_value=9876543):
            runtime.shutdown()
        self.signal.assert_not_called()
        self.proc.wait.assert_not_called()
