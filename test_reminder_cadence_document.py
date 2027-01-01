"""Document frequency is not the delivery frequency of a local reminder."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class DocumentCadence(TestCase):
    def parse(self, raw):
        return propose(raw, now=datetime(2095, 4, 9, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_rule_uses_only_the_instruction_cadence_and_keeps_original_text(self):
        p = self.parse("每周五下午三点提醒我整理这份每日清单")
        self.assertEqual(p.get("recurring_preview"),
                         {"text": "整理这份每日清单", "minute": "15:00", "weekday": 4, "zone": "UTC+08:00"})
        self.assertNotIn("payload", p)

    def test_second_schedule_or_bound_is_not_part_of_the_document_name(self):
        for raw in ("明天09:00提醒我核对每日交接表，以后每周重复",
                    "明天09:00提醒我每天核对交接表", "明天09:00提醒我核对每日重复事项",
                    "明天09:00提醒我核对每日交接表之后每个工作日重复一次",
                    "每天09:00提醒我核对每日交接表，连续三天"):
            with self.subTest(raw=raw):
                p = self.parse(raw)
                self.assertEqual(p["status"], "clarify")
                self.assertNotIn("recurring_preview", p)
                self.assertNotIn("payload", p)

    def test_due_followup_keeps_annotated_document_as_next_step(self):
        p = self.parse("记录跟进月末核算，下一步核对每月对账单，提醒明天09:00")
        self.assertEqual((p["status"], p["kind"], p.get("requires_confirmation")),
                         ("proposal", "followup", True))
        self.assertEqual(p.get("payload"), {"text": "月末核算", "next_step": "核对每月对账单",
                                             "due_at": "2095-04-10T01:00:00+00:00"})

    def test_http_single_reminder_only_after_approval_and_survives_restart(self):
        def call(port, path, data=None):
            status, result = request(port, path, data)
            self.assertEqual(status, 200, result)
            return result

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "app.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成核对"})["id"]
                path = BASE + "/threads/" + tid + "/proposals"
                msg = {"text": "提醒我2095-04-11 09:00核对每日交接表", "timezone": "+08:00"}
                result = call(port, path, msg)
                self.assertEqual(result.get("status"), "proposal", result)
                p = result["proposal"]
                self.assertEqual(p["preview_local_time"], "2095-04-11T09:00:00+08:00")
                self.assertEqual(p["payload"]["text"], "核对每日交接表")
                self.assertEqual(call(port, BASE)["reminders"], [])
                self.assertEqual(call(port, BASE + "/recurring")["rules"], [])
                receipt = call(port, path, {"id": p["id"], "decision": "approve"})["proposal"]["receipt"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], row["due_at"]),
                                 (receipt["reminder_id"], "核对每日交接表", "2095-04-11T01:00:00.000000+00:00"))
                self.assertEqual(call(port, BASE + "/recurring")["rules"], [])
