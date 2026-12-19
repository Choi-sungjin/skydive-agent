"""The app selector accepts user interaction only. No app is launched in these tests."""
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from subprocess import DEVNULL,PIPE
from skydive import launch


class LaunchTests(TestCase):
    def check(self, raw):
        with patch.object(launch,"HELPER") as helper, patch.object(launch.subprocess,"Popen") as spawn:
            child=spawn.return_value.__enter__.return_value
            child.communicate.return_value=(raw,None)
            child.returncode=0
            result=launch.pick(Event())
            self.assertEqual(spawn.call_args.args,([helper],))
            self.assertEqual(spawn.call_args.kwargs["stdin"],DEVNULL)
            self.assertEqual(spawn.call_args.kwargs["stdout"],PIPE)
            return result

    def test_verified_identity_only(self):
        self.assertEqual(self.check(b'{"ok":true,"pid":42,"bundle":"org.example.Test"}'),(42,"org.example.Test"))

    def test_bad_payloads_fail_closed(self):
        for data in [b'{"ok":true,"pid":true,"bundle":"a"}',b'{"ok":true,"pid":12,"bundle":"/app"}',
                     b'{"ok":true,"pid":42,"pid":43,"bundle":"a.b"}',b'{}',b'[]',b'x'*4097]:
            with self.assertRaises(ValueError):
                self.check(data)
        with self.assertRaisesRegex(ValueError,"cancelled"):
            self.check(b'{"ok":false,"error":"cancelled"}')
