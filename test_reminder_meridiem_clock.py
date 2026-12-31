"""The explicit AM/PM belongs to the clock, not to the reminder body."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


ZONE = timezone(timedelta(hours=8))
NOW = datetime(2095, 2, 13, 20, tzinfo=ZONE)


class MeridiemClock(unittest.TestCase):
    def test_http_projection_confirm_and_cold_fire_use_actual_pm_and_midnight(self):
        def call(port, route, body=None):
            code, obj = request(port, route, body)
            self.assertEqual(code, 200, obj)
            return obj

        cases = [
            ("提醒我2095-02-15 09:30 PM核对夜班留样", "核对夜班留样", datetime(2095, 2, 15, 21, 30, tzinfo=ZONE)),
            ("2095-02-16 12:05 a.m. 提醒我登记新一班", "登记新一班", datetime(2095, 2, 16, 0, 5, tzinfo=ZONE)),
        ]
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            with local_app(db) as port:
                key = call(port, BASE + "/threads", {"title": "值班表"})["id"]
                route = BASE + "/threads/" + key + "/proposals"
                receipts = []
                for msg, title, due in cases:
                    p = call(port, route, {"text": msg, "timezone": "+08:00"})["proposal"]
                    self.assertEqual((p["preview_local_time"], p["payload"]["text"], p["payload"]["due_at"]),
                                     (due.isoformat(), title, utc(due)))
                    self.assertEqual(len(call(port, BASE)["reminders"]), len(receipts))
                    receipt = call(port, route, {"id": p["id"], "decision": "approve"})["proposal"]["receipt"]
                    receipts.append(receipt["reminder_id"])
            with local_app(db) as port:
                actual = {r["id"]: (r["text"], r["due_at"]) for r in call(port, BASE)["reminders"]}
                self.assertEqual(actual, {key: (title, utc(due)) for key, (_, title, due) in zip(receipts, cases)})
            with closing(AssistantStore(db)) as store:
                for rid, (_, title, due) in zip(receipts, cases):
                    self.assertEqual(store.tick(due - timedelta(microseconds=1)), [])
                    self.assertEqual(len(store.tick(due)), 1)
                    alert, = store.thread_alerts(key)
                    self.assertEqual((alert["reminder_id"], alert["text"]), (rid, title))
                    self.assertTrue(store.dismiss(alert["id"]))
                    self.assertEqual(store.tick(due), [])

    def test_qualified_clock_boundaries_recurring_and_literal_task_names(self):
        for clock, hour in (("12:00 AM", 0), ("12:00 P.M.", 12), ("1:00pm", 13),
                            ("上午09:00am", 9), ("晚上09:00pm", 21)):
            with self.subTest(clock=clock):
                p = propose("提醒我明天" + clock + "核对留样", now=NOW, tz=ZONE)
                self.assertEqual(p["preview_local_time"], f"2095-02-14T{hour:02d}:00:00+08:00")
                self.assertEqual(p["payload"]["text"], "核对留样")
        for clock in ("00:10 AM", "13:15 PM", "晚上09:00 AM", "09:30 AM/PM", "09:30 PM或AM",
                      "09:30 PM 和 AM", "09:30 PM PDT", "09:30 PM America/New_York "):
            with self.subTest(clock=clock):
                self.assertEqual(propose("提醒我明天" + clock + "核对清单", now=NOW, tz=ZONE)["status"], "clarify")
        for title in ("PM2.5读数", "AMOUNT字段", "PM清单"):
            sep = "，" if title == "PM清单" else " "
            p = propose("提醒我明天09:30" + sep + title, now=NOW, tz=ZONE)
            self.assertEqual(p["payload"]["text"], title)
            self.assertEqual(p["preview_local_time"], "2095-02-14T09:30:00+08:00")
        p = propose("提醒我每天09:30 p.m.核对清单", now=NOW, tz=ZONE)
        self.assertEqual((p["recurring_preview"]["minute"], p["recurring_preview"]["text"]), ("21:30", "核对清单"))
