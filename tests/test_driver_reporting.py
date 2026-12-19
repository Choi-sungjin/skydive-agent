"""Synthetic CLI and local-model replies. No account, model or network access."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import drivers


ANSWER = '{"answer":"테스트 완료"}'


def claude(*models, **extra):
    info = dict(type="result", result=ANSWER, modelUsage={m: {"outputTokens": 7} for m in models})
    info.update(extra)
    return json.dumps(info).encode()


class ReportingTests(TestCase):
    def setUp(self):
        create = patch("skydive.drivers.subprocess.Popen")
        self.spawn = create.start()
        self.addCleanup(create.stop)
        self.child = self.spawn.return_value
        self.child.returncode = 0
        # Only the directory's existence is needed to select the two mock profiles.
        folder = patch("skydive.drivers.profile_root")
        self.addCleanup(folder.stop)
        folder.start().return_value.__truediv__.return_value.is_dir.return_value = True

    def test_claude_envelope_preserves_answer_and_reports_single_model(self):
        for provider in ("claude-personal", "claude-team"):
            self.child.communicate.return_value = (claude("claude-opus-4-6"), b"")
            self.assertEqual(drivers.ask(provider, "테스트"), "테스트 완료")
            self.assertEqual(drivers.last_model(), "claude-opus-4-6")
            argv = self.spawn.call_args.args[0]
            self.assertEqual(argv[argv.index("--output-format") + 1], "json")
            self.assertEqual(argv[argv.index("--tools") + 1], "")

    def test_plain_text_and_ambiguous_metadata_do_not_guess(self):
        for raw in (claude(), claude("claude-a", "claude-b"), claude("claude-test/profile"),
                    claude("claude-user@example.org"), ANSWER.encode()):
            self.child.communicate.return_value = (raw, b"")
            self.assertEqual(drivers.ask("claude-personal", "text"), "테스트 완료")
            self.assertEqual(drivers.last_model(), "")
        self.child.communicate.return_value = (b"plain assistant text", b"")
        self.assertEqual(drivers.run_cli("claude-personal", "text"), "plain assistant text")

    def test_codex_reads_only_stderr_header(self):
        self.child.communicate.return_value = (
            ANSWER.encode(), b"model:  gpt-5.4-mini\nprovider: openai\nuser\nmodel: gpt-echo\n")
        self.assertEqual(drivers.ask("codex", "test"), "테스트 완료")
        self.assertEqual(drivers.last_model(), "gpt-5.4-mini")
        for diagnostic in (b"user\nmodel: gpt-echo\n", b"model: /tmp/name", b"model: gpt-x@domain",
                           b"model: gpt-id extra text", b"model: private", b""):
            self.child.communicate.return_value = (b"model: gpt-claim", diagnostic)
            drivers.run_cli("codex", "test")
            self.assertEqual(drivers.last_model(), "")

    def test_unknown_model_and_failed_requests_clear_previous_metadata(self):
        self.child.communicate.return_value = (ANSWER.encode(), b"model: gpt-example\n")
        drivers.run_cli("codex", "test")
        self.assertEqual(drivers.last_model(), "gpt-example")
        drivers.run_cli("grok", "test")
        self.assertIn("--output-format", self.spawn.call_args.args[0])
        self.assertEqual(drivers.last_model(), "")
        drivers.run_cli("codex", "test")
        self.child.communicate.return_value = (claude("claude-test", is_error=True), b"")
        with self.assertRaisesRegex(ValueError, "^provider_failed$"):
            drivers.run_cli("claude-personal", "text")
        self.assertEqual(drivers.last_model(), "")
        self.child.communicate.return_value = (ANSWER.encode(), b"model: gpt-example\n")
        drivers.run_cli("codex", "test")
        stopped = Event()
        stopped.set()
        with self.assertRaisesRegex(ValueError, "^cancelled$"):
            drivers.query("codex", "test", stopped=stopped)
        self.assertEqual(drivers.last_model(), "")

    def test_ollama_response_and_configured_tag(self):
        with patch("skydive.drivers.build_opener") as opener, \
                patch.dict(os.environ, SKYDIVE_OLLAMA_MODEL="small:1.5b"):
            reply = opener.return_value.open.return_value.__enter__.return_value
            for metadata, expected in (({}, "small:1.5b"), ({"model": "small:latest"}, "small:latest"),
                                       ({"model": "/tmp/invalid"}, "")):
                reply.read.return_value = json.dumps(dict(metadata, response=ANSWER)).encode()
                self.assertEqual(drivers.ask("ollama", "test"), "테스트 완료")
                self.assertEqual(drivers.last_model(), expected)
            self.spawn.assert_not_called()

    def test_grok_usage_envelope_omits_private_metadata(self):
        blob = dict(type="result", text=ANSWER, modelUsage={"grok-4.6":{}},
                    sessionId="not-for-output",thought="not-for-output")
        self.child.communicate.return_value = (json.dumps(blob).encode(),b"")
        self.assertEqual(drivers.ask("grok","test"),"테스트 완료")
        self.assertEqual(drivers.last_model(),"grok-4.6")

    def test_concurrent_workers_cannot_see_each_others_model(self):
        barrier = Barrier(2)
        parent_model = drivers.last_model()

        def spawn(argv, **_):
            process = Mock(returncode=0)
            process.communicate.return_value = ((claude("claude-test"), b"") if argv[0] == "claude"
                                                 else (ANSWER.encode(), b"model: gpt-test\n"))
            return process

        def invoke(name):
            self.assertEqual(drivers.last_model(), "")
            drivers.ask(name, "text")
            barrier.wait(timeout=5)
            return drivers.last_model()

        self.spawn.side_effect = spawn
        with ThreadPoolExecutor(max_workers=2) as workers:
            replies = list(workers.map(invoke, ("claude-personal", "codex")))
        self.assertEqual(replies, ["claude-test", "gpt-test"])
        self.assertEqual(drivers.last_model(), parent_model)
