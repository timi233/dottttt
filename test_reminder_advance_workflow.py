"""Owner-reviewed lead time must survive a date rollover and cold reads."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from assistant_store import AssistantStore, utc


ZONE = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 31, 20, tzinfo=ZONE)
DUE = datetime(2026, 12, 31, 23, 45, tzinfo=ZONE)
REQUEST = "明天00:15提醒我去北馆签到，提前半小时提醒"


class AdvanceWorkflow(unittest.TestCase):
    def test_new_year_advance_fires_only_at_reviewed_instant_and_keeps_event_context(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "private.sqlite"
            with closing(AssistantStore(db)) as store:
                thread = store.new_thread("夜班")["id"]
                preview = store.append_proposal(thread, REQUEST, tz=ZONE, now=NOW)["proposal"]
                self.assertEqual(preview["preview_local_time"], DUE.isoformat())
                self.assertEqual(preview["payload"]["due_at"], utc(DUE))
                self.assertIn("去北馆签到", preview["payload"]["text"])
                self.assertIn("2027-01-01 00:15", preview["payload"]["text"])
                self.assertEqual(store.reminders(), [])
                self.assertEqual(store.thread_alerts(thread), [])
                confirmed = store.decide_proposal(thread, preview["id"], True, now=NOW)
                rid = confirmed["receipt"]["reminder_id"]
            with closing(AssistantStore(db)) as store:
                self.assertEqual([(r["id"], r["due_at"]) for r in store.reminders()], [(rid, utc(DUE))])
                self.assertEqual(store.tick(DUE - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(DUE)), 1)
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["message_id"], alert["text"]),
                                 (rid, preview["message_id"], preview["payload"]["text"]))
                self.assertEqual(store.tick(DUE + timedelta(minutes=30)), [])
                self.assertTrue(store.dismiss(alert["id"]))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.thread_alerts(thread), [])
                self.assertEqual(store.notification_snapshot()["alerts"], [])
                self.assertEqual(store.reminders()[0]["state"], "fired")

    def test_lead_is_elapsed_time_across_spring_gap_with_no_guessed_event(self):
        try:
            zone = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("system tzdata unavailable")
        now = datetime(2027, 3, 13, 20, tzinfo=zone)
        with TemporaryDirectory() as tmp, closing(AssistantStore(Path(tmp)/"test.sqlite")) as store:
            thread = store.new_thread("设备读数")["id"]
            p = store.append_proposal(thread, "提醒我明天03:15核对读数，提前３０分钟提醒我",
                                      tz=zone, now=now)["proposal"]
            self.assertEqual(p["preview_local_time"], "2027-03-14T01:45:00-05:00")
            self.assertEqual(p["payload"]["due_at"], utc("2027-03-14T06:45:00Z"))
            self.assertIn("2027-03-14 03:15-04:00", p["payload"]["text"])
            gap = store.append_proposal(thread, "提醒我明天02:15核对读数，提前３０分钟提醒我",
                                        tz=zone, now=now)
            self.assertEqual(gap["reason"], "local_clock_gap_or_fold")
            self.assertEqual(store.reminders(), [])

    def test_ambiguous_offsets_or_elapsed_alert_never_publish_an_action(self):
        with TemporaryDirectory() as tmp, closing(AssistantStore(Path(tmp)/"test.sqlite")) as store:
            t = store.new_thread("合成样品")["id"]
            for text in ("明天00:15提醒我去北馆签到，另外提前半小时提醒",
                         "明天00:15提醒我去北馆签到，提前30分钟或10分钟提醒",
                         "明天00:15提醒我去北馆签到，提前30分钟或10分钟",
                         "明天00:15提醒我去北馆签到，提前30分钟左右",
                         "明天00:15提醒我去北馆签到，提前半小时提醒，提前一小时提醒",
                         "明天00:15提醒我去北馆签到，提前30分钟",
                         "今天20:10提醒我去北馆签到，提前十五分钟提醒"):
                with self.subTest(text=text):
                    row = store.append_proposal(t, text, tz=ZONE, now=NOW)
                    self.assertEqual(row["status"], "clarify")
            self.assertEqual(store.proposals(t, now=NOW), [])
            self.assertEqual(store.reminders(), [])
            for author_text in ("核对提前30分钟的读数", "去北馆签到，提前30分钟到场"):
                p = store.append_proposal(t, "明天00:15提醒我"+author_text, tz=ZONE, now=NOW)["proposal"]
                self.assertEqual(p["preview_local_time"], "2027-01-01T00:15:00+08:00")
                self.assertEqual(p["payload"]["text"], author_text)
