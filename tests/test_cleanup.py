"""Filesystem fixtures and synthetic AX helper receipts. Never open or close real windows."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skydive import cleanup
from skydive.artifacts import Workspace


def report(**apps):
    data = dict(editor={}, preview={}, finder={})
    data.update(apps)
    return subprocess.CompletedProcess([], 0, json.dumps(data).encode())


class CleanupTests(TestCase):
    def stub(self, target, **kwargs):
        item = patch(target, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.stub("pathlib.Path.home", return_value=self.home)
        self.host = self.home / "close-results"
        self.host.touch(mode=0o700)
        self.stub("skydive.cleanup.HOST", new=self.host)
        self.run = self.stub("skydive.cleanup.subprocess.run")
        self.stub("skydive.cleanup.sleep")
        self.first = Workspace().directory
        self.second = Workspace().directory

    def test_only_selected_folders_once_then_read_only_verification(self):
        self.run.side_effect = [
            report(editor=dict(found=1, eligible=1, requested=1),
                   preview=dict(found=1, eligible=1, requested=1),
                   finder=dict(found=1, eligible=1, requested=1)),
            report(finder=dict(found=1, eligible=1)),
            report(),
        ]
        result = cleanup.close_results([self.second.name, self.first.name, self.first.name])
        self.assertTrue(result["ok"])
        self.assertEqual((result["found"], result["requested"], result["closed"], result["remaining"]),
                         (3, 3, 3, 0))
        for request, action in zip(self.run.call_args_list, ["--close", "--list", "--list"], strict=True):
            self.assertEqual(request.args[0], [str(self.host), action, *sorted([self.first.name, self.second.name])])
            self.assertFalse(request.kwargs.get("shell"))
            self.assertEqual(request.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(request.kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(set(request.kwargs["env"]), {"HOME", "PATH"})

    def test_edited_tabs_and_windows_without_a_close_button_are_left_alone(self):
        untouched = report(editor=dict(found=1, edited=1), finder=dict(found=1, protected=1),
                           preview=dict(found=1))
        self.run.side_effect = [untouched, untouched]
        result = cleanup.close_results([self.first.name])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "protected_results")
        self.assertEqual((result["edited"], result["protected"], result["remaining"]), (1, 2, 3))
        self.assertEqual(result["closed"], 0)
        self.assertEqual([c.args[0][1] for c in self.run.call_args_list], ["--close", "--list"])

    def test_requested_is_not_a_verified_close(self):
        issued = report(preview=dict(found=1, eligible=1, requested=1))
        self.run.side_effect = [issued] + [report(preview=dict(found=1, eligible=1))] * 4
        result = cleanup.close_results([self.first.name])
        self.assertEqual(result["error"], "results_still_open")
        self.assertEqual((result["requested"], result["closed"], result["remaining"]), (1, 0, 1))
        self.assertEqual(sum(c.args[0][1] == "--close" for c in self.run.call_args_list), 1)

    def test_no_matches_is_a_noop(self):
        self.run.return_value = report()
        result = cleanup.close_results([self.first.name])
        self.assertTrue(result["ok"])
        self.assertEqual((result["closed"], result["remaining"]), (0, 0))

    def test_global_selectors_options_and_untrusted_folders_never_launch(self):
        for scope in (None, [], "generated", self.first.name, [self.first.name, "generated"],
                      ["--list"], ["/tmp"], [self.first], ["../" + self.first.name],
                      [self.first.name + "\n"], [False], ["a" * 15], ["A" * 16]):
            with self.subTest(scope=scope):
                self.assertEqual(cleanup.close_results(scope)["error"], "invalid_result_scope")
        link = self.first.parent / "1234567890abcdef"
        link.symlink_to(self.first, target_is_directory=True)
        self.second.chmod(0o755)
        for bad in (link.name, self.second.name, "f" * 16):
            self.assertEqual(cleanup.close_results([self.first.name, bad])["error"], "unsafe_result_folder")
        self.run.assert_not_called()

    def test_missing_helper_or_bad_receipt_never_claims_success(self):
        with patch.object(cleanup, "HOST", self.home / "missing"):
            self.assertEqual(cleanup.close_results([self.first.name])["error"], "build_native_first")
        self.run.assert_not_called()
        for invalid in (subprocess.TimeoutExpired("helper", 1), OSError("private text"),
                        subprocess.CompletedProcess([], 2, b"private text"),
                        subprocess.CompletedProcess([], 0, b"{}"),
                        report(editor=dict(found=0, eligible=1)), report(finder=dict(found=True)),
                        report(preview=dict(found=-1)), report(unknown={})):
            self.run.side_effect = [report(editor=dict(found=1, eligible=1, requested=1)), invalid]
            result = cleanup.close_results([self.first.name])
            self.assertEqual(result["error"], "cleanup_unavailable")
            self.assertIsNone(result["remaining"])
            self.assertNotIn("private text", str(result))
            self.assertEqual(result["closed"], 0)

    def test_fixture_tracks_workers_and_unwinds_even_on_test_failure(self):
        original = Workspace.__init__
        self.run.return_value = report()
        with self.assertRaisesRegex(RuntimeError, "^fixture failed$"):
            with cleanup.cleanup_test_results() as summary:
                ignored = Workspace(self.home / "different-root")
                with ThreadPoolExecutor(max_workers=1) as worker:
                    tracked = worker.submit(Workspace).result()
                extra = Workspace()
                raise RuntimeError("fixture failed")
        self.assertIs(Workspace.__init__, original)
        self.assertTrue(summary["ok"])
        names = self.run.call_args_list[0].args[0][2:]
        self.assertEqual(set(names), {tracked.directory.name, extra.directory.name})
        self.assertNotIn(self.first.name, names)
        self.assertNotIn(ignored.directory.name, names)
        self.assertNotIn(Workspace().directory.name, names)

    def test_fixture_does_not_scan_existing_results_when_no_workspace_is_created(self):
        with cleanup.cleanup_test_results() as summary:
            Workspace(self.home / "outside")
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["closed"], 0)
        self.run.assert_not_called()
