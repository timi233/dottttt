"""凌晨十二点 means the beginning of the named civil day, never its end."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class SpokenMidnight(unittest.TestCase):
    def preview(self, text):
        # Apr 10 at 23:55 for the user. 明天凌晨十二点 is five minutes away.
        return propose(text, now=datetime(2095, 4, 10, 15, 55, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_explicit_civil_day_and_minutes(self):
        for clock, minute in (("十二点", 0), ("十二点半", 30), ("１２点一刻", 15),
                              ("12点四十五分", 45), ("零点半", 30)):
            with self.subTest(clock=clock):
                p = self.preview("明天凌晨" + clock + "提醒我交班")
                self.assertEqual(p["status"], "proposal", p)
                self.assertTrue(p["requires_confirmation"])
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 (f"2095-04-11T00:{minute:02}:00+08:00", "交班"))
        self.assertEqual(self.preview("今天凌晨十二点半提醒我交班").get("reason"),
                         "future_time_required")

    def test_no_inferred_rollover_or_override_of_explicit_clock_formats(self):
        for clock, reason in (("晚上十二点半", "clock_invalid"), ("凌晨12:30", "clock_invalid"),
                              ("凌晨十二时半", "clock_invalid"), ("凌晨十二点半PM", "clock_invalid"),
                              ("十二点半", "clock_ambiguous")):
            with self.subTest(clock=clock):
                p = self.preview("明天" + clock + "提醒我交班")
                self.assertEqual((p["status"], p.get("reason")), ("clarify", reason))
        self.assertEqual(self.preview("明天中午十二点半提醒我交班")["preview_local_time"],
                         "2095-04-11T12:30:00+08:00")

    def test_http_one_confirmation_and_exact_cold_receipt(self):
        def ok(port, route, body=None):
            code, result = request(port, route, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "night.sqlite"
            with local_app(db) as port:
                tid = ok(port, BASE + "/threads", {"title": "夜班提醒"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def preview(phrase):
                    return ok(port, route, {"text": phrase, "timezone": "+08:00"})
                r = preview("每天凌晨十二点半提醒我交班")
                self.assertEqual(r.get("reason"), "recurrence_rule_preview")
                self.assertEqual(r["recurring_preview"]["minute"], "00:30")
                self.assertEqual(ok(port, BASE + "/recurring")["rules"], [])
                p = preview("提醒我2095-04-11凌晨十二点半交班")["proposal"]
                self.assertEqual(p["preview_local_time"], "2095-04-11T00:30:00+08:00")
                self.assertEqual(ok(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                accepted = ok(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(ok(port, route, decision)["proposal"], accepted)
                row, = ok(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (accepted["receipt"]["reminder_id"], "交班",
                                  datetime(2095, 4, 10, 16, 30, tzinfo=timezone.utc)))
