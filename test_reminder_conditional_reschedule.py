"""A local timer cannot choose a different alarm time after observing an event."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class ConditionalRescheduling(TestCase):
    def draft(self, tail):
        return propose("明天09:00提醒我核对清单，" + tail,
                       now=datetime(2027, 1, 1, tzinfo=timezone.utc), tz=timezone.utc)

    def test_explicit_conditional_shifts_are_not_fixed_instants(self):
        for tail in ("如果开会就把提醒推迟半小时", "若会议延期，就将提醒时间改到11:00",
                     "如果开会，把提醒提前到08:40", "要是下雨则把本次提醒延后一个半小时",
                     "如果开会就把提醒时间调整到后天上午十点"):
            with self.subTest(tail=tail):
                row = self.draft(tail)
                self.assertEqual((row["status"], row["reason"]), ("clarify", "conditional_delivery_not_supported"))
                self.assertNotIn("payload", row)

    def test_task_condition_and_deterministic_correction_stay_distinct(self):
        for literal in ("如果开会就把会议时间改到11:00", "若库存不足就把补货时间推迟半小时",
                        "如果开会就把提醒时间改到11:00的测试记录归档"):
            with self.subTest(literal=literal):
                self.assertEqual(self.draft(literal)["payload"],
                                 {"text": "核对清单，" + literal, "due_at": "2027-01-02T09:00:00+00:00"})
        self.assertEqual(self.draft("把提醒时间改到11:00")["payload"],
                         {"text": "核对清单", "due_at": "2027-01-02T11:00:00+00:00"})

    def test_http_correction_confirms_once_and_survives_restart(self):
        def call(port, path, data=None):
            code, result = request(port, path, data)
            self.assertEqual(code, 200, result)
            return result

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成测试"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def post(tail):
                    return call(port, route, {"text": "明天09:00提醒我核对清单，" + tail, "timezone": "+08:00"})
                for tail in ("如果开会就把提醒推迟半小时", "若会议延期，就将提醒时间改到11:00"):
                    result = post(tail)
                    self.assertEqual((result["status"], result["reason"]), ("clarify", "conditional_delivery_not_supported"))
                self.assertEqual(call(port, route)["proposals"], [])
                p = post("把提醒时间改到11:00")["proposal"]
                when = datetime.fromisoformat(p["preview_local_time"])
                self.assertEqual((when.hour, when.minute, p["payload"]["text"]), (11, 0, "核对清单"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                saved = call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"], saved)
                only, = call(port, BASE)["reminders"]
                self.assertEqual((only["id"], only["text"], datetime.fromisoformat(only["due_at"])),
                                 (saved["receipt"]["reminder_id"], "核对清单", when))
