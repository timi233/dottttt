"""A weekend is not an exact replacement date for a single alarm."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class WeekendRevision(TestCase):
    original = "明天下午三点提醒我去读书，改到"

    def test_whole_weekend_target_needs_a_day_but_an_event_name_stays_literal(self):
        def preview(target):
            return propose(self.original + target, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                           tz=timezone(timedelta(hours=8)))

        for target in ("周末", "这个周末", "本周末上午", "下个周末上午九点", "下周末 09:30"):
            with self.subTest(target=target):
                p = preview(target)
                self.assertEqual((p["status"], p.get("reason")), ("clarify", "weekend_day_required"))
                self.assertNotIn("payload", p)
        for target in ("周末班", "周末读书会", "周末上午九点的读书会"):
            with self.subTest(target=target):
                p = preview(target)
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "去读书，改到" + target))

    def test_no_stale_plan_and_only_the_approved_specific_day_survives_restart(self):
        def call(port, path, body=None):
            status, result = request(port, path, body)
            self.assertEqual(status, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "weekend.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "周末阅读"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def draft(target):
                    return call(port, route, {"text": self.original + target, "timezone": "+08:00"})
                self.assertEqual(draft("下个周末上午九点").get("reason"), "weekend_day_required")
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                p = draft("2095-04-16上午九点")["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["text"], p["state"]),
                                 ("2095-04-16T09:00:00+08:00", "去读书", "pending"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                receipt = call(port, route, decision)["proposal"]["receipt"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"]["receipt"], receipt)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (receipt["reminder_id"], "去读书",
                                  datetime(2095, 4, 16, 1, tzinfo=timezone.utc)))
