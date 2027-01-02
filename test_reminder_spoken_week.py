"""Week corrections with the spoken classifier must not preserve an old alarm."""
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class SpokenWeekCorrection(unittest.TestCase):
    zone = timezone(timedelta(hours=8))

    def preview(self, target):
        # Locally Friday, December 30; the coming Monday is in the new year.
        return propose("明天下午三点提醒我去图书馆，改到" + target,
                       now=datetime(2095, 12, 30, 4, tzinfo=timezone.utc), tz=self.zone)

    def test_scoped_spoken_week_changes_the_alarm_not_the_title(self):
        for phrase, day in (("下个星期一上午九点", "2096-01-02"),
                            ("下个礼拜一上午九点", "2096-01-02"),
                            ("下下个星期二上午九点", "2096-01-10"),
                            ("这个星期日上午九点", "2096-01-01")):
            with self.subTest(target=phrase):
                p = self.preview(phrase)
                self.assertEqual(p.get("preview_local_time"), day + "T09:00:00+08:00")
                self.assertEqual(p["payload"]["text"], "去图书馆")
                self.assertTrue(p["requires_confirmation"])

    def test_unscoped_or_past_week_is_not_the_previous_alarm(self):
        for target, reason in (("礼拜一上午九点", "weekday_scope_required"),
                               ("上个星期五上午九点", "future_time_required")):
            p = self.preview(target)
            self.assertEqual((p["status"], p.get("reason")), ("clarify", reason))
            self.assertNotIn("payload", p)
        literal = "下个星期一上午九点的读书小组"
        p = self.preview(literal)
        self.assertEqual(p["preview_local_time"], "2095-12-31T15:00:00+08:00")
        self.assertEqual(p["payload"]["text"], "去图书馆，改到" + literal)

    def test_http_only_the_revised_alarm_survives_confirmation_and_restart(self):
        def call(port, route, body=None):
            code, result = request(port, route, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "week.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成读书安排"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                p = call(port, route, {"text": "明天下午三点提醒我去图书馆，改到下个星期一上午九点",
                                       "timezone": "+08:00"})["proposal"]
                today = datetime.fromisoformat(p["created_at"]).astimezone(self.zone).date()
                expected = datetime.combine(today + timedelta(days=7 - today.weekday()),
                                            time(9), self.zone)
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 (expected.isoformat(), "去图书馆"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                receipt = call(port, route, decision)["proposal"]["receipt"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"]["receipt"], receipt)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (receipt["reminder_id"], "去图书馆", expected))
