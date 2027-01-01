"""The spoken whole-hour word 钟 is not part of the task or a precision override."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class WholeHourWord(unittest.TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_calendar_marker_and_reminder_first_forms(self):
        for text, body in (("明天下午三点钟提醒我取样", "取样"),
                           ("提醒我明天下午三点钟，取样", "取样"),
                           ("提醒我明天下午三点钟 核对钟表", "核对钟表"),
                           ("提醒我明天下午三点钟表盘点", "钟表盘点"),
                           ("提醒我明天下午三点钟楼集合", "钟楼集合")):
            with self.subTest(text=text):
                p = self.parse(text)
                self.assertEqual(p["status"], "proposal")
                self.assertTrue(p["requires_confirmation"])
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", body))

    def test_precision_and_single_instant_constraints_still_apply(self):
        for tail in ("左右取样", "之前取样", "到下午四点取样", "或下午四点取样"):
            with self.subTest(tail=tail):
                p = self.parse("提醒我明天下午三点钟" + tail)
                self.assertEqual((p["status"], p.get("reason")), ("clarify", "single_time_required"))
                self.assertNotIn("payload", p)

    def test_actual_proposal_endpoint_and_cold_idempotent_confirm(self):
        def ok(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "clock.sqlite"
            with local_app(db) as port:
                tid = ok(port, BASE + "/threads", {"title": "合成提醒"})["id"]
                path = f"{BASE}/threads/{tid}/proposals"
                def preview(text):
                    return ok(port, path, {"text": text, "timezone": "+08:00"})
                self.assertEqual(preview("提醒我2095-04-11下午三点钟左右，取样")["status"], "clarify")
                self.assertEqual(ok(port, path)["proposals"], [])
                p = preview("2095-04-11下午三点钟，请提醒我取样")["proposal"]
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-11T15:00:00+08:00", "取样"))
                self.assertEqual(ok(port, BASE)["reminders"], [])
                confirm = {"id": p["id"], "decision": "approve"}
                accepted = ok(port, path, confirm)["proposal"]
            with local_app(db) as port:
                self.assertEqual(ok(port, path, confirm)["proposal"], accepted)
                row, = ok(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (accepted["receipt"]["reminder_id"], "取样", datetime(2095,4,11,7,tzinfo=timezone.utc)))
