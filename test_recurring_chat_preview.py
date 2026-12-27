"""Bounded recurring-rule chat preview: no proposal, grant or durable write."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import sqlite3
import unittest

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)
CHINA = timezone(timedelta(hours=8))


class PureRecurringChatPreview(unittest.TestCase):
    def test_exact_supported_recurring_utterances(self):
        for raw, text, minute, weekday in (
                ("每天上午九点提醒我检查清单", "检查清单", "09:00", None),
                ("请每周五下午三点半提醒我整理周报", "整理周报", "15:30", 4),
                ("提醒我每星期天 18:15 整理桌面", "整理桌面", "18:15", 6),
                ("每天０９：２５ 提醒我核对待办", "核对待办", "09:25", None)):
            with self.subTest(raw=raw):
                result = propose(raw, now=NOW, tz=CHINA)
                expected = dict(text=text, zone="UTC+08:00", minute=minute, weekday=weekday)
                self.assertEqual((result["status"], result["reason"], result["recurring_preview"]),
                                 ("clarify", "recurrence_rule_preview", expected))
                self.assertNotIn("proposal", result)
                self.assertNotIn("payload", result)
                self.assertNotIn("epoch", result)
                for part in (minute, text, "UTC+08:00", "未安排", "重启"):
                    self.assertIn(part, result["message"])

    def test_ambiguous_and_unsupported_rules_not_prefilled(self):
        for raw in (
                "每天九点提醒我核对清单",
                "每周五24:00提醒我核对清单",
                "每天上午九点80分提醒我核对清单",
                "每天09:00或10:00提醒我核对清单",
                "每天09:00提醒我核对清单，每半小时重复",
                "每天09:00提醒我核对清单，节假日除外",
                "每周一到周五09:00提醒我核对清单",
                "每天09:00提醒我核对清单直到月底",
                "每天09:00提醒我核对清单只持续一周",
                "每天09:00提醒我核对清单仅限本月",
                "每天09:00提醒我" + "x"*161,
                "每月最后一天09:00提醒我核对清单",
                "从下个月开始每天09:00提醒我核对清单",
                "每天北京时间09:00提醒我核对清单",
                "每天09:00提醒我核对清单, then repeat every other week.",
                "每天09:00提醒我核对清单，周末不提醒",
                "老板说每天09:00提醒我核对清单",
                "不要每天09:00提醒我核对清单",
                "每天09:00提醒我发送邮件"):
            with self.subTest(raw=raw):
                result = propose(raw, now=NOW, tz=CHINA)
                self.assertNotIn("recurring_preview", result)
                self.assertNotEqual(result["status"], "proposal")

    def test_exact_zone_identity_not_conflated_with_fixed_offset(self):
        for zone, expected in ((timezone.utc, "UTC"),
                               (timezone(timedelta(hours=-3, minutes=-30)), "UTC-03:30")):
            result = propose("每天16:45提醒我核对清单", now=NOW, tz=zone)
            self.assertEqual(result["recurring_preview"]["zone"], expected)
        try:
            zone = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("no installed IANA data")
        result = propose("每天02:30提醒我核对清单", now=NOW, tz=zone)
        self.assertEqual(result["recurring_preview"]["zone"], "America/New_York")
        self.assertIn("夏令时", result["message"])
        self.assertIn("跳过", result["message"])
        self.assertIn("第一次", result["message"])


class RealRecurringChatPreview(unittest.TestCase):
    def call(self, port, route, data=None):
        status, result = request(port, route, data)
        self.assertEqual(status, 200)
        return result

    def test_readonly_prefill_and_existing_explicit_rule_activation(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "app.sqlite"
            with local_app(db) as port:
                tid = self.call(port, BASE + "/threads", {"title": "预览规则"})["id"]
                history = BASE + "/threads/" + tid
                route = history + "/proposals"
                query = {"text": "每周五下午三点半提醒我核对清单", "timezone": "+08:00"}
                wrong = self.call(port, route, {**query, "timezone": "Invalid/Timezone"})
                self.assertEqual(wrong["reason"], "invalid_timezone")
                self.assertNotIn("recurring_preview", wrong)
                for _ in range(2):
                    result = self.call(port, route, query)
                    self.assertEqual((result["status"], result["reason"]), ("clarify", "recurrence_rule_preview"))
                    spec = result["recurring_preview"]
                    self.assertEqual(spec, {"text":"核对清单", "zone":"UTC+08:00", "minute":"15:30", "weekday":4})
                    self.assertNotIn("proposal", result)
                epoch = self.call(port, BASE + "/recurring")["epoch"]
                self.assertEqual(self.call(port, BASE + "/recurring")["rules"], [])
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
                # A prefill specification alone is not an executable mutation.
                self.assertEqual(request(port, BASE + "/recurring", spec)[0], 400)
            with closing(sqlite3.connect(db)) as sql:
                rows = sql.execute("SELECT name FROM sqlite_schema WHERE name='assistant_recurring_rules'").fetchall()
                self.assertEqual(rows, [])
                for table in ("assistant_reminders", "assistant_alerts", "assistant_followups", "assistant_local_proposals"):
                    self.assertEqual(sql.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))
            with local_app(db) as port:
                state = self.call(port, BASE + "/recurring")
                self.assertEqual(state["rules"], [])
                self.assertNotEqual(state["epoch"], epoch)
                create = {"op": "create", "id": "1"*32, "epoch": epoch, **spec}
                self.assertEqual(request(port, BASE + "/recurring", create)[0], 400)
                # This represents the existing explicit Save and Enable action,
                # not an implied chat approval or a fallback retry.
                created = self.call(port, BASE + "/recurring", {**create, "epoch": state["epoch"]})["rule"]
                self.assertTrue(created["active"])
                self.assertEqual({k: created[k] for k in spec}, spec)
            with local_app(db) as port:
                rules = self.call(port, BASE + "/recurring")["rules"]
                self.assertEqual(len(rules), 1)
                self.assertFalse(rules[0]["active"])
                self.assertEqual({k: rules[0][k] for k in spec}, spec)
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
