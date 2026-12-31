"""A compound lead time is not part of the reminder title or a second alert."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class CompoundAdvance(unittest.TestCase):
    def test_explicit_compound_amounts_and_literal_tasks_are_distinct(self):
        zone = timezone(timedelta(hours=8))
        now = datetime(2095, 4, 11, 12, tzinfo=zone)
        prefix = "提醒我明天00:15核对留样，提前"
        for raw, expected in (("一个半小时", "22:45"), ("１个小时３０分钟", "22:45"),
                              ("二小时半", "21:45"), ("1小时十五分钟", "23:00")):
            with self.subTest(raw=raw):
                plan = propose(prefix + raw + "提醒我", now=now, tz=zone)
                self.assertEqual(plan["status"], "proposal")
                self.assertEqual(plan["preview_local_time"], "2095-04-11T" + expected + ":00+08:00")
                self.assertEqual(plan["payload"]["text"], "核对留样（事项时间：2095-04-12 00:15+08:00）")
                bare = propose(prefix + raw, now=now, tz=zone)
                self.assertEqual((bare["status"], bare.get("reason")), ("clarify", "advance_time_required"))
        for raw in ("一个半小时左右", "一小时三十分钟或十分钟", "一个半小时或两个半小时提醒",
                    "一小时九十分钟提醒", "零个半小时提醒", "1小时0分钟提醒"):
            with self.subTest(raw=raw):
                plan = propose(prefix + raw, now=now, tz=zone)
                self.assertEqual((plan["status"], plan.get("reason")), ("clarify", "advance_time_required"))
        for task in ("核对提前一个半小时的记录", "核对留样，提前1小时30分钟到场"):
            plan = propose("提醒我明天00:15" + task, now=now, tz=zone)
            self.assertEqual(plan["preview_local_time"], "2095-04-12T00:15:00+08:00")
            self.assertEqual(plan["payload"]["text"], task)

    def test_http_bare_lead_no_plan_then_one_cold_alert_at_reviewed_elapsed_instant(self):
        def call(port, route, body=None):
            code, output = request(port, route, body)
            self.assertEqual(code, 200, output)
            return output
        with TemporaryDirectory() as root:
            db = Path(root)/"sample.sqlite"
            due = datetime(2095, 4, 11, 22, 45, tzinfo=timezone(timedelta(hours=8)))
            event = due + timedelta(minutes=90)
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title":"合成排班"})["id"]
                route = BASE + "/threads/" + thread + "/proposals"
                def submit(lead):
                    return call(port, route, {"text":"提醒我2095-04-12 00:15核对留样，提前" + lead,
                                              "timezone":"+08:00"})
                for bare in ("一个半小时", "1小时30分钟", "一个半小时或两个半小时"):
                    bad = submit(bare)
                    self.assertEqual((bad["status"], bad.get("reason")), ("clarify", "advance_time_required"))
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                plan = submit("一个半小时提醒我")["proposal"]
                self.assertEqual(plan["preview_local_time"], due.isoformat())
                self.assertEqual(plan["payload"]["due_at"], utc(due))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id":plan["id"], "decision":"approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], row["due_at"]), (rid, plan["payload"]["text"], utc(due)))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(due - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(due)), 1)
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["message_id"], alert["text"]),
                                 (rid, plan["message_id"], "核对留样（事项时间：2095-04-12 00:15+08:00）"))
                self.assertEqual(store.tick(event), [])
