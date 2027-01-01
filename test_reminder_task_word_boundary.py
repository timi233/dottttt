"""An initial 一 in the task is not a one-minute clock suffix."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class TaskWordBoundary(unittest.TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_initial_word_is_part_of_task_not_minute(self):
        for task in ("一起复盘", "一同核对清单", "一并整理票据", "一对一复盘"):
            for clock in ("下午三点", "１５时"):
                with self.subTest(clock=clock, task=task):
                    p = self.parse("提醒我明天" + clock + task)
                    self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                     ("2095-04-11T15:00:00+08:00", task))

    def test_real_clock_minutes_still_count(self):
        for clock, minute in (("三点一分", "01"), ("三点一刻", "15"), ("三点三刻", "45"),
                              ("三点半", "30"), ("三点二十五分", "25")):
            with self.subTest(clock=clock):
                p = self.parse("提醒我明天下午" + clock + "一起复盘")
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 (f"2095-04-11T15:{minute}:00+08:00", "一起复盘"))
        p = self.parse("提醒我明天下午三点十一取样")
        self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                         ("2095-04-11T15:11:00+08:00", "取样"))

    def test_unclear_hour_or_multiple_times_not_proposed(self):
        for clock, reason in (("三点", "clock_ambiguous"), ("下午三点或四点", "single_time_required")):
            p = self.parse("提醒我明天" + clock + "一起复盘")
            self.assertEqual((p["status"], p.get("reason")), ("clarify", reason))
            self.assertNotIn("payload", p)

    def test_http_confirm_once_restart_keeps_hour_and_whole_task(self):
        def call(port, endpoint, body=None):
            code, answer = request(port, endpoint, body)
            self.assertEqual(code, 200, answer)
            return answer

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "taskword.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成复盘"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def preview(when):
                    return call(port, route, {"text": "提醒我2095-04-11" + when + "一起复盘",
                                              "timezone": "+08:00"})
                self.assertEqual(preview("三点")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                p = preview("下午三点")["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "一起复盘"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                saved = call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"], saved)
                only, = call(port, BASE)["reminders"]
                self.assertEqual((only["id"], only["text"], datetime.fromisoformat(only["due_at"])),
                                 (saved["receipt"]["reminder_id"], "一起复盘",
                                  datetime(2095, 4, 11, 7, tzinfo=timezone.utc)))
