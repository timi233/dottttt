"""A finite series cannot be handed off as an open-ended local rule."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


class BoundedRecurringReminder(TestCase):
    def preview(self, text):
        return propose(text, now=datetime(2027, 1, 1, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_finite_series_never_prefills_a_rule_without_an_end(self):
        for raw in (
            "每天上午九点提醒我量血压连续三天",
            "每周五下午三点提醒我核对台账连着提醒两周",
            "提醒我每天 09:00 核对台账 共提醒３次",
            "每天 09:00 提醒我核对台账，共计五次",
            "每天 09:00 提醒我核对台账总计提醒１２次",
            "每天 09:00 提醒我核对台账，连续七天，使用蓝表",
            "每天 09:00 提醒我核对台账连续３天就好",
        ):
            with self.subTest(raw=raw):
                result = self.preview(raw)
                self.assertEqual((result["status"], result.get("reason")),
                                 ("clarify", "recurrence_bound_not_supported"))
                self.assertNotIn("recurring_preview", result)
                self.assertNotIn("payload", result)
                self.assertIn("未安排", result["message"])

    def test_bound_in_the_name_of_a_task_remains_literal(self):
        for task in ("核对连续三天的血压记录", "检查连续七天内的温度数据",
                     "整理共计三次采样的记录", "核对连续两周报表"):
            with self.subTest(task=task):
                result = self.preview("每天上午九点提醒我" + task)
                self.assertEqual(result["recurring_preview"],
                                 {"text": task, "zone": "UTC+08:00", "minute": "09:00", "weekday": None})

    def test_http_finite_series_no_write_then_separate_oneoff_needs_approval(self):
        def call(port, route, body=None):
            status, result = request(port, route, body)
            self.assertEqual(status, 200, result)
            return result

        due = datetime(2095, 4, 12, 1, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "finite.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成提醒验收"})["id"]
                history = BASE + "/threads/" + tid
                route = history + "/proposals"
                result = call(port, route, {"text": "每天上午九点提醒我抄表连续三天", "timezone": "+08:00"})
                self.assertEqual(result["reason"], "recurrence_bound_not_supported")
                self.assertNotIn("recurring_preview", result)
            with local_app(db) as port:
                self.assertEqual(call(port, history)["messages"], [])
                self.assertEqual(call(port, BASE + "/recurring")["rules"], [])
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                proposal = call(port, route, {"text": "2095-04-12 09:00提醒我抄表", "timezone": "+08:00"})["proposal"]
                self.assertEqual(proposal["preview_local_time"], "2095-04-12T09:00:00+08:00")
                self.assertEqual(call(port, BASE)["reminders"], [])
                receipt = call(port, route, {"id": proposal["id"], "decision": "approve"})["proposal"]["receipt"]
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.thread_alerts(tid), [])
                self.assertEqual(store.tick(due - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(due)), 1)
                self.assertEqual(store.tick(due + timedelta(days=1)), [])
                alert, = store.thread_alerts(tid)
                self.assertEqual((alert["reminder_id"], alert["text"]), (receipt["reminder_id"], "抄表"))
