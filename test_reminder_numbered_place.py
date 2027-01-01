"""Numbers belonging to a meeting place cannot silently become clock minutes."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class NumberedPlace(unittest.TestCase):
    def preview(self, phrase):
        return propose("提醒我明天" + phrase, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_whole_place_and_explicit_minutes(self):
        for phrase, minute, task in (
            ("下午三点二楼开会", 0, "二楼开会"),
            ("下午三点１２楼大厅集合", 0, "１２楼大厅集合"),
            ("下午三点二号会议室开会", 0, "二号会议室开会"),
            ("下午三点二十分二楼集合", 20, "二楼集合"),
            ("下午三点二十分2楼集合", 20, "2楼集合"),
            ("下午三点二十，十二楼取件", 20, "十二楼取件"),
            ("下午三点十一取样", 11, "取样"),
        ):
            with self.subTest(phrase=phrase):
                p = self.preview(phrase)
                self.assertEqual(p["status"], "proposal")
                self.assertTrue(p["requires_confirmation"])
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 (f"2095-04-11T15:{minute:02}:00+08:00", task))

    def test_hour_precision_and_place_ambiguity(self):
        for phrase, reason in (("三点二楼开会", "clock_ambiguous"),
                               ("下午三点二十楼下等我", "single_time_required"),
                               ("下午三点123楼开会", "single_time_required"),
                               ("下午三点左右二楼集合", "single_time_required"),
                               ("下午三点或四点二楼集合", "single_time_required")):
            with self.subTest(phrase=phrase):
                p = self.preview(phrase)
                self.assertEqual((p["status"], p.get("reason")), ("clarify", reason))
                self.assertNotIn("payload", p)

    def test_http_room_survives_confirmation_and_cold_restart(self):
        def ok(port, route, body=None):
            code, result = request(port, route, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "places.sqlite"
            with local_app(db) as port:
                tid = ok(port, BASE + "/threads", {"title": "办公提醒"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def preview(phrase):
                    return ok(port, route, {"text": "提醒我2095-04-11下午三点" + phrase,
                                            "timezone": "+08:00"})
                self.assertEqual(preview("二十楼下等我")["status"], "clarify")
                self.assertEqual(ok(port, route)["proposals"], [])
                p = preview("二楼开会")["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "二楼开会"))
                self.assertEqual(ok(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                accepted = ok(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(ok(port, route, decision)["proposal"], accepted)
                row, = ok(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (accepted["receipt"]["reminder_id"], "二楼开会",
                                  datetime(2095, 4, 11, 7, tzinfo=timezone.utc)))
