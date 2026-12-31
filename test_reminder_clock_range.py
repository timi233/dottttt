"""A printed time window or pair of candidate times is not one exact alert."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class ReminderClockRange(unittest.TestCase):
    def test_calendar_window_and_literal_task_punctuation(self):
        now = datetime(2095, 4, 1, tzinfo=timezone.utc)
        def parse(tail):
            return propose("提醒我2095-04-11 09:30" + tail, now=now, tz=timezone.utc)
        for tail in ("–10:30 清点", " — １０：３０ 清点", "——下午三点清点",
                     "／明天09:30清点", "/ 10:45 清点", "−10:30清点"):
            with self.subTest(tail=tail):
                self.assertEqual(parse(tail).get("reason"), "single_time_required")
        for body in ("— 10号柜清点", "/srv/log 核对目录", "核对09:30—10:30值班记录", "——核对交接表"):
            with self.subTest(body=body):
                self.assertEqual(parse(body)["payload"]["text"], body)

    def test_http_clarifies_no_plan_then_one_chosen_time_survives_restart(self):
        def call(port, path, body=None):
            code, obj = request(port, path, body)
            self.assertEqual(code, 200, obj)
            return obj

        with TemporaryDirectory() as root:
            db = Path(root) / "window.sqlite"
            zone = timezone(timedelta(hours=8))
            chosen = datetime(2095, 4, 11, 0, 50, tzinfo=zone)
            task = "核对00:20—00:50交接记录"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "交接"})["id"]
                path = BASE + "/threads/" + thread + "/proposals"
                p = call(port, path, {"text": "提醒我2095-04-11 00:20—00:50核对交接记录",
                                      "timezone": "+08:00"})
                self.assertEqual((p["status"], p.get("reason")), ("clarify", "single_time_required"))
                self.assertEqual(call(port, path)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                plan = call(port, path, {"text": "提醒我2095-04-11 00:50" + task,
                                         "timezone": "+08:00"})["proposal"]
                self.assertEqual((plan["preview_local_time"], plan["payload"]["due_at"], plan["payload"]["text"]),
                                 (chosen.isoformat(), utc(chosen), task))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, path, {"id": plan["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                (r,) = call(port, BASE)["reminders"]
                self.assertEqual((r["id"], r["due_at"], r["text"]), (rid, utc(chosen), task))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(chosen - timedelta(minutes=30)), [])
                self.assertEqual(len(store.tick(chosen)), 1)
                self.assertEqual(store.thread_alerts(thread)[0]["reminder_id"], rid)
                self.assertEqual(store.tick(chosen), [])
