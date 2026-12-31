"""A one-off timer cannot promise to evaluate a delivery condition."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


class ConditionalDelivery(TestCase):
    # These cases exercise wording at UTC+08:00, not regional clock rules.
    zone = timezone(timedelta(hours=8))

    def preview(self, task):
        return propose("2095-04-12 09:30提醒我" + task,
                       now=datetime(2095, 4, 11, tzinfo=timezone.utc), tz=self.zone)

    def test_condition_is_not_a_fixed_time_alarm(self):
        for task in (
            "带伞，如果下雨才提醒", "带伞；但仅在降雨时提醒", "带伞，若天气放晴就跳过",
            "核对清单，如果已经完成就跳过这次提醒", "核对清单；如果已经完成，则不提醒",
            "带伞，只有气温低于零度才提醒我一下", "带伞，仅在下雨的情况下提醒",
            "带伞，如果下雨才提醒，备注是蓝伞", "带伞。如果下雨就提醒我",
        ):
            with self.subTest(task=task):
                result = self.preview(task)
                self.assertEqual((result["status"], result.get("reason")),
                                 ("clarify", "conditional_delivery_not_supported"))
                self.assertNotIn("payload", result)

    def test_conditions_inside_the_task_remain_literal(self):
        for task in ("查看如果下雨的应对方案", "核对清单，如果数量不符就标红",
                     "检查采样单，若已登记就跳过该条目", "检查草稿，如果下雨才提醒的规则也要保留",
                     "查看日志，仅在当天的记录中查找提醒"):
            with self.subTest(task=task):
                result = self.preview(task)
                self.assertEqual(result["status"], "proposal")
                self.assertEqual(result["payload"]["text"], task)
                self.assertEqual(result["preview_local_time"], "2095-04-12T09:30:00+08:00")

    def test_http_condition_creates_no_proposal_reminder_or_alert_after_restart(self):
        def call(port, path, body=None):
            status, result = request(port, path, body)
            self.assertEqual(status, 200, result)
            return result

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "local.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "本机提醒验收"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                result = call(port, route, {"text": "提醒我2095-04-12 09:30带伞，仅在下雨时提醒",
                                            "timezone": "+08:00"})
                self.assertEqual(result["status"], "clarify")
                self.assertIn("未安排", result["message"])
                self.assertEqual(call(port, route)["proposals"], [])
            with local_app(db) as port:
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(datetime(2095, 4, 13, tzinfo=timezone.utc)), [])
                self.assertEqual(store.thread_alerts(thread), [])
