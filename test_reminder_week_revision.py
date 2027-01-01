"""A corrected weekday must not silently keep the superseded alarm."""
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class WeekRevision(TestCase):
    zone = timezone(timedelta(hours=8))

    def parse(self, raw):
        # In the workspace this is Monday, January 5; in UTC it is Sunday.
        return propose(raw, now=datetime(2026, 1, 4, 18, tzinfo=timezone.utc), tz=self.zone)

    def test_week_after_next_uses_workspace_monday_not_the_old_due_date(self):
        for raw in ("提醒我下下周一上午九点核对表格", "下下星期一09:00提醒我核对表格",
                    "下周五10:30提醒我核对表格，改到下下周一上午九点"):
            with self.subTest(raw=raw):
                plan = self.parse(raw)
                self.assertEqual(plan.get("preview_local_time"), "2026-01-19T09:00:00+08:00")
                self.assertEqual(plan["payload"]["text"], "核对表格")

    def test_unqualified_weekday_has_no_implicit_week_but_document_name_is_literal(self):
        for target in ("周五上午九点", "星期一", "礼拜二 10:30", "周一上午九点或周二上午九点"):
            with self.subTest(target=target):
                plan = self.parse("明天09:00提醒我核对表格，改到" + target)
                self.assertEqual(plan["status"], "clarify")
                self.assertNotIn("payload", plan)
        for target in ("周五上午九点的资料夹", "二楼会议室"):
            with self.subTest(target=target):
                plan = self.parse("明天09:00提醒我核对表格，改到" + target)
                self.assertEqual(plan["payload"]["text"], "核对表格，改到" + target)
                self.assertEqual(plan["preview_local_time"], "2026-01-06T09:00:00+08:00")

    def test_http_only_the_explicitly_reviewed_weekday_survives_restart(self):
        def call(port, route, data=None):
            status, result = request(port, route, data)
            self.assertEqual(status, 200, result)
            return result

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成排班"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def draft(target):
                    return call(port, route, {"text": "明天09:00提醒我核对表格，改到" + target,
                                              "timezone": "+08:00"})
                self.assertEqual(draft("周五上午九点")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                proposal = draft("下下周一上午九点")["proposal"]
                today = datetime.fromisoformat(proposal["created_at"]).astimezone(self.zone).date()
                monday = today + timedelta(days=14 - today.weekday())
                expected = datetime.combine(monday, time(9), self.zone)
                self.assertEqual(proposal["preview_local_time"], expected.isoformat())
                self.assertEqual(proposal["payload"]["text"], "核对表格")
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id": proposal["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (rid, "核对表格", expected))
