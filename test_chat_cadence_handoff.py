"""Ordinary chat must not offer a one-shot action for a separate repeat clause."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from test_proposal_http import BASE, local_app, request


class CadenceHandoff(unittest.TestCase):
    def call(self, port, route, data=None):
        status, result = request(port, route, data)
        self.assertEqual(status, 200)
        return result

    def test_supported_rule_has_a_real_manual_destination_without_implicitly_creating_it(self):
        with TemporaryDirectory() as tmp, local_app(Path(tmp) / "app.sqlite") as port:
            tid = self.call(port, BASE + "/threads", {"title": "提醒"})["id"]
            history = BASE + "/threads/" + tid
            for text in ("每天上午九点提醒我检查清单", "每周五 09:00 提醒我检查清单"):
                row = self.call(port, history + "/proposals", {"text": text, "timezone": "+08:00"})
                self.assertEqual((row["status"], row["reason"]), ("clarify", "recurrence_rule_preview"))
                self.assertIn("周期提醒", row["message"])
                self.assertIn("未安排", row["message"])
                self.assertNotIn("proposal", row)
            # The recommended ordinary rule route really is available. No chat
            # proposal, template, activation grant or one-off was created.
            self.assertEqual(self.call(port, BASE + "/recurring")["rules"], [])
            self.assertEqual(self.call(port, history + "/proposals")["proposals"], [])
            self.assertEqual(self.call(port, history)["messages"], [])

    def test_explicit_repeat_qualifiers_never_become_one_shot_reminders_or_followups(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "app.sqlite"
            with local_app(db) as port:
                tid = self.call(port, BASE + "/threads", {"title": "核对重复请求"})["id"]
                history = BASE + "/threads/" + tid
                route = history + "/proposals"
                cases = (
                    ("明天09:00提醒我核对清单，之后每半小时重复一次", "reminder"),
                    ("明天09:00提醒我核对清单，每一刻钟一次", "reminder"),
                    ("每半小时提醒我核对清单", "reminder"),
                    ("明天09:00提醒我核对清单，工作日重复", "reminder"),
                    ("明天09:00提醒我整理日报，以后周一到周五都要提醒", "reminder"),
                    ("记个跟进：清单；下一步核对结果；提醒时间：明天上午九点，之后每半小时重复一次", "followup"),
                )
                for text, kind in cases:
                    with self.subTest(text=text):
                        row = self.call(port, route, {"text": text, "timezone": "+08:00"})
                        self.assertEqual((row["status"], row.get("kind"), row.get("reason")),
                                         ("clarify", kind, "recurring_not_supported"))
                        self.assertNotIn("proposal", row)
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
            with local_app(db) as port:
                self.assertEqual(self.call(port, route)["proposals"], [])
                self.assertEqual(self.call(port, history)["messages"], [])
                self.assertEqual(self.call(port, BASE + "/recurring")["rules"], [])
                state = self.call(port, BASE)
                self.assertEqual((state["alerts"], state["reminders"], state["followups"]), ([], [], []))
                # An interval inside the name of a record isn't an instruction.
                # Preserve its literal content and the actionable one-shot preview.
                for body in ("核对每半小时的读数", "检查工作日重复记录", "核对周一到周五的统计",
                             "检查日志，每半小时一次的采样数据"):
                    with self.subTest(body=body):
                        text = "明天09:00提醒我" + body
                        pending = self.call(port, route, {"text": text, "timezone": "+08:00"})["proposal"]
                        self.assertEqual((pending["state"], pending["payload"]["text"]), ("pending", body))
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM assistant_reminders").fetchone(), (0,))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM assistant_followups").fetchone(), (0,))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM assistant_alerts").fetchone(), (0,))
