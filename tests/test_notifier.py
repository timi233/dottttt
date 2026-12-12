import unittest
from unittest import mock

from botd.notifier import (LogNotifier, MacOSNotifier, MultiNotifier, PhoneNotifier,
                           _applescript_string, make_notifier, notify)
from botd.store import Store


class NotifierTest(unittest.TestCase):
    def test_applescript_escaping(self):
        self.assertEqual(_applescript_string('a "b" \\c'), '"a \\"b\\" \\\\c"')

    def test_macos_uses_osascript(self):
        with mock.patch("botd.notifier.sys.platform", "darwin"), \
             mock.patch("botd.notifier.subprocess.run") as run:
            MacOSNotifier().send('标题"', "正文")
        args = run.call_args[0][0]
        self.assertEqual(args[:2], ["osascript", "-e"])
        self.assertIn('display notification "正文" with title "标题\\""', args[2])

    def test_phone_is_a_stub(self):
        with self.assertRaises(NotImplementedError):
            PhoneNotifier().send("t", "b")

    def test_multi_tolerates_one_failing_channel(self):
        log = LogNotifier()
        MultiNotifier([PhoneNotifier(), log]).send("t", "b")
        self.assertEqual(log.sent, [("t", "b")])

    def test_factory(self):
        self.assertIsInstance(make_notifier({"kind": "macos"}), MacOSNotifier)
        self.assertIsInstance(make_notifier({"kind": ["macos", "log"]}), MultiNotifier)

    def test_failed_delivery_is_logged_and_retried_next_time(self):
        store = Store(":memory:")
        result = notify(store, PhoneNotifier(), run_id="r", job="j", level="warn", title="t",
                        body="b", cooldown_minutes=60)
        self.assertEqual(result, "failed")
        log = LogNotifier()
        self.assertEqual(notify(store, log, run_id="r", job="j", level="warn", title="t", body="b",
                                cooldown_minutes=60), "sent")
        self.assertEqual(notify(store, log, run_id="r", job="j", level="warn", title="t", body="b",
                                cooldown_minutes=60), "deduped")


if __name__ == "__main__":
    unittest.main()
