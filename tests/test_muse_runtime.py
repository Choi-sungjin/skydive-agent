"""No runtime, network or existing configuration. Only fake children and a temporary HOME."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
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
        self.connect = stack.enter_context(patch.object(runtime, "HTTPConnection"))
        self.spawn = stack.enter_context(patch.object(runtime.subprocess, "Popen"))
        self.proc = self.spawn.return_value
        self.proc.poll.return_value = None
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
        settings = {k: v for k, v in options["env"].items() if k.startswith("OLLAMA_")}
        self.assertEqual(settings, dict(OLLAMA_HOST="127.0.0.1:11443", OLLAMA_NO_CLOUD="1",
                                        OLLAMA_NOPRUNE="1", OLLAMA_NUM_PARALLEL="1",
                                        OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_CONTEXT_LENGTH="8192"))
        self.assertNotIn("ANTHROPIC_API_KEY", options["env"])
        for channel in ("stdin", "stdout", "stderr"):
            self.assertEqual(options[channel], subprocess.DEVNULL)
        self.assertIs(runtime._owned, self.proc)
        runtime.shutdown()
        runtime.shutdown()
        self.proc.terminate.assert_called_once()
        self.proc.wait.assert_called_once_with(timeout=2)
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
        self.proc.terminate.assert_called_once()
        self.assertIsNone(runtime._owned)

    def test_start_timeout_reaps_unresponsive_child(self):
        self.env["SKYDIVE_MUSE_PORT"] = "11443"
        self.conn.connect.side_effect = ConnectionRefusedError()
        self.proc.wait.side_effect = [subprocess.TimeoutExpired("fake", 2), 0]
        with patch.object(runtime, "monotonic", side_effect=[0, 0, 0, runtime._START_TIMEOUT+1]), \
                self.assertRaisesRegex(ValueError, "provider_timeout"):
            runtime.ensure()
        self.proc.terminate.assert_called_once()
        self.proc.kill.assert_called_once()
        self.assertEqual(self.proc.wait.call_args_list, [call(timeout=2), call(timeout=1)])
        self.assertIsNone(runtime._owned)
