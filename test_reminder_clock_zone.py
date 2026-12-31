"""Do not treat a named zone on a copied schedule as a local task title."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class ReminderClockZone(unittest.TestCase):
    def test_qualified_clock_and_literal_task_boundaries(self):
        now = datetime(2095, 4, 1, tzinfo=timezone.utc)
        def parse(text):
            return propose(text, now=now, tz=timezone.utc)
        for prefix, clock in (("明天", "09:30 JST"), ("明天", "上午九点（JST）"),
                              ("明天", "09:30 ( Asia/Tokyo )"),
                              ("每天", "下午三点 HKT"), ("每天", "09:30 AM（JST）")):
            with self.subTest(prefix=prefix, clock=clock):
                obj = parse("提醒我" + prefix + clock + "核对留样")
                self.assertEqual((obj["status"], obj["reason"]), ("clarify", "timezone_not_supported"))
        f = parse("记录跟进样板，下一步核对留样，提醒时间明天09:30 Asia/Tokyo")
        self.assertEqual((f["kind"], f["reason"]), ("followup", "timezone_not_supported"))
        for sep, title in (("", "核对09:30 JST交接单"), ("，", "JST清单"), (" ", "JSTools盘点"),
                           ("", "（JST样本）核对"), ("", "（备注）核对 Asia/Tokyo 配置")):
            with self.subTest(title=title):
                obj = parse("提醒我明天09:30" + sep + title)
                self.assertEqual(obj["payload"]["text"], title)

    def test_http_wrong_zone_no_plan_then_correct_local_minute_exactly_once(self):
        def call(port, path, body=None):
            code, obj = request(port, path, body)
            self.assertEqual(code, 200, obj)
            return obj
        chosen = datetime(2095, 4, 11, 8, 30, tzinfo=timezone(timedelta(hours=8)))
        body = "核对09:30 JST交接记录"
        with TemporaryDirectory() as root:
            db = Path(root) / "schedule.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成排班"})["id"]
                path = BASE + "/threads/" + thread + "/proposals"
                def submit(text):
                    return call(port, path, {"text": text, "timezone": "+08:00"})
                for label in ("JST", "Asia/Tokyo", "（JST）"):
                    p = submit("提醒我2095-04-11 09:30 " + label + " 核对交接记录")
                    self.assertEqual((p["status"], p.get("reason")), ("clarify", "timezone_not_supported"))
                self.assertEqual(call(port, path)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                plan = submit("提醒我2095-04-11 08:30" + body)["proposal"]
                self.assertEqual((plan["payload"]["text"], plan["preview_local_time"], plan["payload"]["due_at"]),
                                 (body, chosen.isoformat(), utc(chosen)))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, path, {"id": plan["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], row["due_at"]), (rid, body, utc(chosen)))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(chosen - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(chosen)), 1)
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["text"]), (rid, body))
                self.assertEqual(store.tick(chosen + timedelta(hours=1)), [])
