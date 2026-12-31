"""A printed weekday on a calendar is a constraint on the local date."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class CalendarWeekday(unittest.TestCase):
    def test_http_conflict_never_creates_a_plan_corrected_local_date_survives_restart(self):
        def call(port, route, body=None):
            code, obj = request(port, route, body)
            self.assertEqual(code, 200, obj)
            return obj

        zone = timezone(timedelta(hours=8))
        # Local Monday, still Sunday UTC; must validate the civil date, not UTC.
        due = datetime(2095, 4, 11, 0, 15, tzinfo=zone)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "weekday.sqlite"
            with local_app(db) as port:
                key = call(port, BASE + "/threads", {"title": "夜班交接"})["id"]
                route = BASE + "/threads/" + key + "/proposals"
                # The 10th is Sunday. Do not interpret 周一 as part of the task.
                answer = call(port, route, {"text": "提醒我2095-04-10 00:15（周一）核对轮班单", "timezone": "+08:00"})
                self.assertEqual((answer["status"], answer.get("reason")), ("clarify", "weekday_mismatch"))
                self.assertNotIn("proposal", answer)
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                p = call(port, route, {"text": "2095-04-11（星期一）00:15提醒我核对轮班单", "timezone": "+08:00"})["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["due_at"], p["payload"]["text"]),
                                 (due.isoformat(), utc(due), "核对轮班单"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                yes = call(port, route, {"id": p["id"], "decision": "approve"})["proposal"]
                rid = yes["receipt"]["reminder_id"]
            with local_app(db) as port:
                (r,) = call(port, BASE)["reminders"]
                self.assertEqual((r["id"], r["text"], r["due_at"]), (rid, "核对轮班单", utc(due)))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(due - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(due)), 1)
                self.assertEqual(store.thread_alerts(key)[0]["reminder_id"], rid)
                self.assertEqual(store.tick(due), [])

    def test_local_date_relative_followup_clock_suffix_and_literal_task(self):
        # This checks civil-date grammar at an explicitly chosen +08 offset,
        # not IANA lookup or DST (covered separately in test_assistant_proposal).
        # Keep every case runnable on hosts without an IANA timezone database.
        zone = timezone(timedelta(hours=8))
        now = datetime(2095, 4, 9, 20, tzinfo=timezone.utc)  # Sunday at +08:00
        def parse(text):
            return propose(text, now=now, tz=zone)
        for msg in ("明天(周一)08:45提醒我核对排班", "提醒我明天08:45（星期一）核对排班",
                    "明天08:45 AM (礼拜一) 提醒我核对排班"):
            with self.subTest(msg=msg):
                p = parse(msg)
                self.assertEqual((p.get("preview_local_time"), p.get("payload", {}).get("text")),
                                 ("2095-04-11T08:45:00+08:00", "核对排班"))
        for msg in ("明天(周日)08:45提醒我核对排班", "明天08:45（星期天）提醒我核对排班",
                    "记录跟进轮班，下一步核对名册，提醒明天(周日)08:45"):
            with self.subTest(msg=msg):
                self.assertEqual(parse(msg).get("reason"), "weekday_mismatch")
        for suffix, reason in (("（周一）(周日)", "single_time_required"),
                               ("（周一）PM", "single_time_required"),
                               ("（周一）Asia/Tokyo", "timezone_not_supported")):
            with self.subTest(suffix=suffix):
                self.assertEqual(parse("提醒我明天08:45" + suffix + " 核对排班").get("reason"), reason)
        p = parse("提醒我明天08:45核对（周日）归档记录")
        self.assertEqual(p["payload"]["text"], "核对（周日）归档记录")
        p = parse("提醒我明天08:45，（周日）归档记录")
        self.assertEqual(p["payload"]["text"], "（周日）归档记录")
        p = parse("提醒我明天08:45（周一例会）点名")
        self.assertEqual(p["payload"]["text"], "（周一例会）点名")
