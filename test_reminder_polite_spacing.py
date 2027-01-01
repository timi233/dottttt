"""A polite prefix may be followed by whitespace, never by literal ASCII s."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class PoliteSpacing(unittest.TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_clock_first_modal_and_spaces_keep_exact_task(self):
        for polite in ("请 ", "请你帮我  ", "麻烦你\u3000", "帮我"):
            with self.subTest(polite=polite):
                p = self.parse("明天下午三点，" + polite + "提醒我带上 s 样品")
                self.assertEqual(p["status"], "proposal")
                self.assertTrue(p["requires_confirmation"])
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "带上 s 样品"))

    def test_extra_content_is_not_silently_discarded(self):
        for polite in ("请s", "请sss", "请先 ", "麻烦你 A "):
            with self.subTest(polite=polite):
                p = self.parse("明天下午三点，" + polite + "提醒我带上样品")
                self.assertNotEqual(p["status"], "proposal")
                self.assertNotIn("payload", p)

    def test_http_no_plan_for_unknown_prefix_then_explicit_confirm_survives_restart(self):
        def call(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "polite.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成清单"})["id"]
                path = f"{BASE}/threads/{tid}/proposals"
                def preview(prefix):
                    return call(port, path, {"text": "2095-04-11 下午三点，" + prefix + "提醒我带上样品",
                                             "timezone": "+08:00"})
                self.assertNotEqual(preview("请s")["status"], "proposal")
                self.assertEqual(call(port, path)["proposals"], [])
                p = preview("麻烦你\u3000")["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "带上样品"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                confirm = {"id": p["id"], "decision": "approve"}
                accepted = call(port, path, confirm)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, path, confirm)["proposal"], accepted)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (accepted["receipt"]["reminder_id"], "带上样品",
                                  datetime(2095, 4, 11, 7, tzinfo=timezone.utc)))
