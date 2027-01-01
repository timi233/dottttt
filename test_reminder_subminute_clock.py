"""An explicitly named seconds field must not become minutes or reminder text."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class SubminuteClock(TestCase):
    def test_chat_returns_minute_correction_for_seconds_not_truncated_oneoff_or_rule(self):
        for raw in ("提醒我明天下午三点四十五秒出发", "提醒我明天下午三点十五分四十秒出发",
                    "明天下午三点半二十秒提醒我出发", "提醒我每天１５时４５秒整理交接表",
                    "每周三 15:05:45 提醒我整理交接表",
                    "记录跟进交接，下一步核对名册，提醒明天15：05：45"):
            with self.subTest(raw=raw):
                result = propose(raw, now=datetime(2027, 1, 1, tzinfo=timezone.utc), tz=timezone.utc)
                self.assertEqual((result["status"], result.get("reason")),
                                 ("clarify", "minute_precision_required"))
                self.assertNotIn("payload", result)
                self.assertNotIn("recurring_preview", result)
                self.assertIn("不会取整", result["message"])

    def test_seconds_in_task_text_are_not_part_of_clock(self):
        for raw, body in (("提醒我明天下午三点十五分校准四十五秒计时器", "校准四十五秒计时器"),
                          ("提醒我明天下午三点十五分，四十五秒的交接演练", "四十五秒的交接演练"),
                          ("提醒我明天下午三点十五分秒表校准", "秒表校准")):
            with self.subTest(raw=raw):
                result = propose(raw, now=datetime(2027, 1, 1, tzinfo=timezone.utc), tz=timezone.utc)
                self.assertEqual(result["payload"], {"due_at": "2027-01-02T15:15:00+00:00", "text": body})

    def test_http_no_proposal_or_rule_then_only_explicit_chosen_minute_survives_restart(self):
        def call(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result

        with TemporaryDirectory() as td:
            db = Path(td) / "clock.sqlite"
            with local_app(db) as port:
                key = call(port, BASE + "/threads", {"title": "合成交接"})["id"]
                path = BASE + "/threads/" + key + "/proposals"
                def submit(raw):
                    return call(port, path, {"text": raw, "timezone": "+08:00"})
                for raw in ("提醒我2095-04-11下午三点四十五秒核对交接表",
                            "提醒我每天１５时４５秒核对交接表"):
                    result = submit(raw)
                    self.assertEqual(result.get("reason"), "minute_precision_required")
                    self.assertNotIn("proposal", result)
                    self.assertNotIn("recurring_preview", result)
                self.assertEqual(call(port, path)["proposals"], [])
                self.assertEqual(call(port, BASE + "/recurring")["rules"], [])
                chosen = submit("提醒我2095-04-11 15:01 核对交接表")["proposal"]
                self.assertEqual(chosen["preview_local_time"], "2095-04-11T15:01:00+08:00")
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, path, {"id": chosen["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["due_at"], row["text"]),
                                 (rid, "2095-04-11T07:01:00.000000+00:00", "核对交接表"))
                self.assertEqual(call(port, BASE + "/recurring")["rules"], [])
