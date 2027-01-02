"""A month segment is not one calendar date; a name using it stays literal."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class MonthPartRevision(TestCase):
    lead = "2095-02-10下午三点提醒我核对账单，改到"

    def preview(self, target):
        return propose(self.lead + target, now=datetime(2095, 2, 1, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_month_segment_cannot_retain_the_old_time(self):
        for target in ("月底下午三点", "下月初上午九点", "月中", "这个月下旬", "二月中旬 09:30",
                       "下个月的月初", "本月末下午", "下个月底上午九点左右"):
            with self.subTest(target=target):
                p = self.preview(target)
                self.assertEqual((p["status"], p.get("reason")), ("clarify", "month_day_required"))
                self.assertNotIn("payload", p)

    def test_exact_month_end_and_literal_names_keep_their_meaning(self):
        p = self.preview("本月最后一天上午九点")
        self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                         ("2095-02-28T09:00:00+08:00", "核对账单"))
        for name in ("月底的对账单", "月底下午三点的对账会", "月中备忘录", "二月中旬版"):
            with self.subTest(name=name):
                p = self.preview(name)
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-02-10T15:00:00+08:00", "核对账单，改到" + name))

    def test_clarification_is_not_saved_and_corrected_date_is_saved_once(self):
        def call(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "local.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "账单核对"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def draft(target):
                    return call(port, route, {"text": self.lead + target, "timezone": "+08:00"})
                self.assertEqual(draft("月底下午三点").get("reason"), "month_day_required")
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                p = draft("2095-02-28上午九点")["proposal"]
                self.assertEqual((p["state"], p["preview_local_time"], p["payload"]["text"]),
                                 ("pending", "2095-02-28T09:00:00+08:00", "核对账单"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                approve = {"id": p["id"], "decision": "approve"}
                receipt = call(port, route, approve)["proposal"]["receipt"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, approve)["proposal"]["receipt"], receipt)
                row, = call(port, BASE)["reminders"]
                due = datetime(2095, 2, 28, 1, tzinfo=timezone.utc)
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (receipt["reminder_id"], "核对账单", due))
