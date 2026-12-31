"""A past reference in a correction is distinct from the requested alarm."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class ElapsedRevision(TestCase):
    zone = timezone(timedelta(hours=8))
    now = datetime(2095, 4, 11, 12, tzinfo=zone)

    def test_only_the_new_future_instant_is_reviewed(self):
        for text, expected in (
            ("提醒我今天09:00核对排班，改到14:30", "2095-04-11T14:30:00+08:00"),
            ("今天09:00提醒我核对排班，推迟到14:30", "2095-04-11T14:30:00+08:00"),
            ("今天09:00提醒我核对排班，顺延至明天00:15", "2095-04-12T00:15:00+08:00"),
        ):
            with self.subTest(text=text):
                plan = propose(text, now=self.now, tz=self.zone)
                self.assertEqual(plan["status"], "proposal")
                self.assertTrue(plan["requires_confirmation"])
                self.assertEqual(plan["preview_local_time"], expected)
                self.assertEqual(plan["payload"]["text"], "核对排班")

    def test_no_revision_no_alarm_and_no_date_guessing(self):
        for text, reason in (
            ("今天09:00提醒我核对排班", "future_time_required"),
            ("提醒我今天09:00核对排班，提前到08:00", "future_time_required"),
            ("提醒我今天09:00核对排班，推迟到00:15", "future_time_required"),
            ("提醒我今天09:00核对排班，改到二楼会议室", "future_time_required"),
            ("提醒我今天09:00核对改到14:30的申请表", "future_time_required"),
            ("提醒我今天09:00核对排班，改到14:30的申请表", "future_time_required"),
            ("提醒我今天09:00核对排班，改到14:30或16:00", "single_time_required"),
            ("提醒我今天25:00核对排班，改到14:30", "clock_invalid"),
            ("今天上午三点提醒我核对排班，改到14:30", "clock_invalid"),
        ):
            with self.subTest(text=text):
                plan = propose(text, now=self.now, tz=self.zone)
                self.assertEqual((plan["status"], plan.get("reason")), ("clarify", reason))
                self.assertNotIn("payload", plan)

    def test_http_requires_consent_then_one_revised_alert_after_restart(self):
        def call(port, route, data=None):
            status, result = request(port, route, data)
            self.assertEqual(status, 200, result)
            return result

        old = datetime(2001, 5, 10, 23, 30, tzinfo=self.zone)
        new = datetime(2095, 5, 11, 0, 15, tzinfo=self.zone)
        prefix = "2001-05-10 23:30提醒我核对排班，改到"
        with TemporaryDirectory() as root:
            db = Path(root) / "example.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成排班"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def preview(tail):
                    return call(port, route, {"text": prefix + tail, "timezone": "+08:00"})
                self.assertEqual(preview("00:15")["reason"], "future_time_required")
                self.assertEqual(call(port, route)["proposals"], [])
                plan = preview("2095-05-11 00:15")["proposal"]
                self.assertEqual((plan["payload"]["due_at"], plan["payload"]["text"]),
                                 (utc(new), "核对排班"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id": plan["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["due_at"], row["text"]), (rid, utc(new), "核对排班"))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(old), [])
                self.assertEqual(store.tick(new - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(new)), 1)
                self.assertEqual(store.tick(new), [])
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["text"]), (rid, "核对排班"))
