"""Naming the reminder time must not turn its correction into a task note."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class NamedTimeRevision(TestCase):
    zone = timezone(timedelta(hours=8))
    now = datetime(2095, 4, 11, 8, tzinfo=zone)

    def test_separately_named_alarm_time_replaces_original_or_asks(self):
        lead = "提醒我明天09:00核对报表，"
        def preview(clause):
            return propose(lead + clause, now=self.now, tz=self.zone)

        for clause, local in (
            ("把提醒时间改到14:30", "2095-04-12T14:30:00+08:00"),
            ("请将提醒时刻调整至后天17:15", "2095-04-13T17:15:00+08:00"),
            ("提醒时间提前到08:15", "2095-04-12T08:15:00+08:00"),
        ):
            with self.subTest(clause=clause):
                row = preview(clause)
                self.assertEqual((row["preview_local_time"], row["payload"]["text"]), (local, "核对报表"))
                self.assertTrue(row["requires_confirmation"])
        for clause, reason in (
            ("把提醒时间改到午饭后", "date_time_required"),
            ("提醒时刻改到", "date_time_required"),
            ("提醒时间改到14:30或16:00", "single_time_required"),
            ("把提醒时间提前到12:00", "single_time_required"),
            ("提醒时间改到14:30的申请表", "single_time_required"),
            ("提醒时间改到14:30；提醒时间调整至17:00", "single_time_required"),
        ):
            with self.subTest(clause=clause):
                row = preview(clause)
                self.assertEqual((row["status"], row.get("reason")), ("clarify", reason))
                self.assertNotIn("payload", row)
        for literal in ("把会议室改到二楼", "改到14:30的申请表", "核对提醒时间改到14:30的变更记录"):
            with self.subTest(literal=literal):
                row = preview(literal)
                self.assertEqual(row["payload"]["text"], "核对报表，" + literal)
                self.assertEqual(row["preview_local_time"], "2095-04-12T09:00:00+08:00")

    def test_explicit_approval_one_revised_alarm_only_after_reopen(self):
        def call(port, path, data=None):
            status, result = request(port, path, data)
            self.assertEqual(status, 200, result)
            return result
        orig = datetime(2095, 4, 11, 9, tzinfo=self.zone)
        target = orig.replace(hour=14, minute=30)
        prefix = "提醒我2095-04-11 09:00核对报表，把提醒时间改到"
        with TemporaryDirectory() as root:
            db = Path(root) / "data.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成报表"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def ask(target_text):
                    return call(port, route, {"text": prefix + target_text, "timezone": "+08:00"})
                self.assertEqual(ask("午饭后")["reason"], "date_time_required")
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                prop = ask("14:30")["proposal"]
                self.assertEqual((prop["preview_local_time"], prop["payload"]["text"]),
                                 (target.isoformat(), "核对报表"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id": prop["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["due_at"], row["text"]), (rid, utc(target), "核对报表"))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(orig), [])
                self.assertEqual(store.tick(target - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(target)), 1)
                self.assertEqual(store.tick(target), [])
                alert, = store.thread_alerts(tid)
                self.assertEqual((alert["reminder_id"], alert["text"]), (rid, "核对报表"))

    def test_named_elapsed_shift_is_relative_to_the_old_alarm_not_to_now(self):
        lead = "提醒我明天09:00核对报表，"
        def parse(tail):
            return propose(lead + tail, now=self.now, tz=self.zone)
        for clause, local in (
            ("把提醒时间推迟半小时", "2095-04-12T09:30:00+08:00"),
            ("将提醒时刻提前十个小时", "2095-04-11T23:00:00+08:00"),
            ("提醒时间顺延一小时二十分钟", "2095-04-12T10:20:00+08:00"),
            ("请把提醒时间延后到11:30", "2095-04-12T11:30:00+08:00"),
        ):
            with self.subTest(clause=clause):
                row = parse(clause)
                self.assertEqual((row.get("preview_local_time"), row.get("payload", {}).get("text")),
                                 (local, "核对报表"))
                self.assertTrue(row["requires_confirmation"])
        for clause in ("把提醒时间推迟一会儿", "提醒时间提前半小时或一小时", "提醒时间延后零分钟",
                       "把提醒时间推迟半小时后", "把提醒时间推迟半小时，改到11:00",
                       "提醒时间提前半小时，提醒时间推迟十分钟"):
            with self.subTest(clause=clause):
                row = parse(clause)
                self.assertEqual(row["status"], "clarify")
                self.assertNotIn("payload", row)
        # These shifts describe the task, not a change to the alarm.
        for literal in ("确认报告延期半小时的原因", "核对提醒时间推迟半小时的记录", "推迟半小时的会议记录"):
            with self.subTest(literal=literal):
                p = parse(literal)
                self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                                 ("2095-04-12T09:00:00+08:00", "核对报表，" + literal))

    def test_named_shift_elapsed_reference_never_authorizes_a_past_result(self):
        for clause, expected in (("提醒时间推迟四小时", "2095-04-11T11:00:00+08:00"),
                                 ("提醒时间推迟半小时", None), ("提醒时间提前半小时", None)):
            with self.subTest(clause=clause):
                p = propose("提醒我今天07:00核对报表，" + clause, now=self.now, tz=self.zone)
                if expected:
                    self.assertEqual((p["preview_local_time"], p["requires_confirmation"]), (expected, True))
                else:
                    self.assertEqual((p["status"], p.get("reason")), ("clarify", "future_time_required"))
                    self.assertNotIn("payload", p)

    def test_http_named_shift_requires_explicit_approval_and_fires_only_once(self):
        def call(port, route, data=None):
            code, obj = request(port, route, data)
            self.assertEqual(code, 200, obj)
            return obj
        orig = datetime(2095, 4, 11, 23, 50, tzinfo=self.zone)
        new = orig + timedelta(minutes=30)
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "named-shift.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成交班"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def ask(tail):
                    return call(port, route, {"text": "2095-04-11 23:50提醒我交班，把提醒时间推迟" + tail,
                                              "timezone": "+08:00"})
                self.assertEqual(ask("15或30分钟")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                plan = ask("半小时")["proposal"]
                self.assertEqual((plan["preview_local_time"], plan["payload"]["text"]), (new.isoformat(), "交班"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id": plan["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["due_at"], row["text"]), (rid, utc(new), "交班"))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(orig), [])
                self.assertEqual(store.tick(new - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(new)), 1)
                self.assertEqual(store.tick(new), [])
                alert, = store.thread_alerts(tid)
                self.assertEqual((alert["reminder_id"], alert["text"]), (rid, "交班"))
