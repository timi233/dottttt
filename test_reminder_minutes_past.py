"""Spoken minutes past the hour are part of the clock, not the task."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class MinutesPast(unittest.TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2027, 1, 1, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_exact_minutes_for_direct_reminder_followup_and_clock_first(self):
        for text in ("提醒我明天下午三点过十分钟核对样品", "明天下午３点过１０分提醒我核对样品",
                     "提醒我明天下午三点过十分，核对样品", "记录跟进样品，下一步核对清单，提醒时间明天下午三点过十分"):
            with self.subTest(text=text):
                p = self.parse(text)
                self.assertEqual(p.get("preview_local_time"), "2027-01-02T15:10:00+08:00")
                self.assertEqual(p["payload"]["text"], "样品" if text.startswith("记录") else "核对样品")

    def test_unspecified_invalid_or_subminute_clock_never_becomes_a_task(self):
        for time, reason in (("过几分钟", "single_time_required"), ("过一会儿", "single_time_required"),
                             ("过10分钟左右", "single_time_required"), ("过60分钟", "clock_invalid"),
                             ("过十分核对", "single_time_required"),
                             ("过几秒", "single_time_required"), ("过一刻钟", "single_time_required"),
                             ("过十秒", "minute_precision_required"), ("过五分三十秒", "minute_precision_required")):
            with self.subTest(time=time):
                p = self.parse("提醒我明天下午三点" + time + "核对样品")
                self.assertEqual((p["status"], p.get("reason")), ("clarify", reason))
                self.assertNotIn("payload", p)

    def test_approximate_spoken_minutes_are_not_an_exact_alarm(self):
        for clock in ("三点十来分", "三点二十几分钟", "三点零几分", "３点２０来分钟"):
            with self.subTest(clock=clock):
                p = self.parse("提醒我明天下午" + clock + "取书")
                self.assertEqual((p["status"], p.get("reason")), ("clarify", "single_time_required"))
                self.assertNotIn("payload", p)
        for clock, task in (("三点十分", "来分配座位"), ("三点", "来分发讲义"),
                            ("三点十五分，", "核对十来分钟的录音")):
            with self.subTest(task=task):
                self.assertEqual(self.parse("提醒我明天下午" + clock + task)["payload"]["text"], task)

    def test_literal_task_start_is_not_consumed(self):
        for separator, task in (("", "过安检"), ("，", "过十分拥挤的闸口"), ("", "过几道检查关")):
            with self.subTest(task=task):
                p = self.parse("提醒我明天下午三点" + separator + task)
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2027-01-02T15:00:00+08:00", task))

    def test_http_confirm_once_restart_keeps_exact_minute_and_clean_text(self):
        def call(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "minutes.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成样品"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def post(text):
                    return call(port, route, {"text": "提醒我2095-04-11下午三点" + text + "核对样品", "timezone": "+08:00"})
                for vague in ("十来分钟", "二十几分"):
                    self.assertEqual(post(vague).get("reason"), "single_time_required")
                self.assertEqual(call(port, route)["proposals"], [])
                p = post("过十分钟")["proposal"]
                self.assertEqual((p["payload"]["text"], p["preview_local_time"]),
                                 ("核对样品", "2095-04-11T15:10:00+08:00"))
                self.assertEqual(post("过几分钟")["status"], "clarify")
                self.assertEqual(len(call(port, route)["proposals"]), 1)
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                saved = call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"], saved)
                only, = call(port, BASE)["reminders"]
                self.assertEqual((only["id"], only["text"], datetime.fromisoformat(only["due_at"])),
                                 (saved["receipt"]["reminder_id"], "核对样品", datetime(2095, 4, 11, 7, 10, tzinfo=timezone.utc)))
