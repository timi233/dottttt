"""A printed list of times is not consent to use only the first clock."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class ReminderClockList(TestCase):
    def test_one_time_and_recurring_share_the_same_second_clock_check(self):
        now = datetime(2095, 1, 1, tzinfo=timezone.utc)
        def parse(text):
            return propose(text, now=now, tz=timezone.utc)

        for day in ("明天", "每天", "每周五"):
            for clock_list in ("09:00、14:30", "09:00　及　下午三点", "09:00 & 18:00",
                               "09:00 ＆ 明天07:00", "09:00 and 14:30", "09:00 OR 16:00",
                               "09:00 PM、22:00", "09:00—16:00"):
                for text in (f"提醒我{day}{clock_list}核对清单", f"{day}{clock_list}提醒我核对清单"):
                    with self.subTest(text=text):
                        result = parse(text)
                        self.assertEqual((result["status"], result.get("reason")), ("clarify", "single_time_required"))
                        self.assertNotIn("payload", result)
                        self.assertNotIn("recurring_preview", result)

        for task in ("核对09:00、14:30清单", "核对 A & B 两栏", "及早整理资料", "android版本", "/srv/log"):
            with self.subTest(task=task):
                self.assertEqual(parse("提醒我明天09:00" + task)["payload"]["text"], task)
                self.assertEqual(parse("提醒我每天09:00" + task)["recurring_preview"]["text"], task)

    def test_http_list_has_no_plan_or_rule_then_chosen_single_time_fires_once(self):
        def call(port, path, body=None):
            code, result = request(port, path, body)
            self.assertEqual(code, 200, result)
            return result

        selected = datetime(2095, 4, 11, 14, 30, tzinfo=timezone(timedelta(hours=8)))
        task = "核对09:00、14:30交接记录"
        with TemporaryDirectory() as root:
            db = Path(root) / "list.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "交接"})["id"]
                route = BASE + "/threads/" + thread + "/proposals"
                def draft(text):
                    return call(port, route, {"text": text, "timezone": "+08:00"})
                for day in ("2095-04-11 ", "每天"):
                    result = draft(f"提醒我{day}09:00、14:30核对清单")
                    self.assertEqual((result["status"], result.get("reason")), ("clarify", "single_time_required"))
                    self.assertNotIn("recurring_preview", result)
                self.assertEqual(call(port, route)["proposals"], [])
                self.assertEqual(call(port, BASE)["reminders"], [])
                preview = draft("提醒我2095-04-11 14:30" + task)["proposal"]
                self.assertEqual((preview["preview_local_time"], preview["payload"]["text"]),
                                 (selected.isoformat(), task))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid = call(port, route, {"id": preview["id"], "decision": "approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                reminder, = call(port, BASE)["reminders"]
                self.assertEqual((reminder["id"], reminder["due_at"], reminder["text"]), (rid, utc(selected), task))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(selected - timedelta(hours=5, minutes=30)), [])
                self.assertEqual(len(store.tick(selected)), 1)
                self.assertEqual(store.tick(selected), [])
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["text"]), (rid, task))
