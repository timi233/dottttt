"""A compound countdown is one elapsed interval, with one approved deadline."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore
from test_proposal_http import BASE, local_app, request


class CompoundCountdown(TestCase):
    zone = timezone(timedelta(hours=8))
    now = datetime(2095, 4, 11, 23, 45, tzinfo=zone)

    def test_elapsed_duration_crosses_midnight_and_keeps_exact_task(self):
        for text, expected in (
            ("一个半小时后提醒我核对排班", 90),
            ("提醒我１个小时１５分钟后核对排班", 75),
            ("提醒我核对排班，时间：两小时半后", 150),
            ("一小时 三十分钟 后提醒我核对排班", 90),
            ("半小时后提醒我核对排班", 30),
            ("提醒我十分钟后核对排班", 10),
        ):
            with self.subTest(text=text):
                p = propose(text, now=self.now, tz=self.zone)
                due = self.now + timedelta(minutes=expected)
                self.assertEqual(p["status"], "proposal")
                self.assertTrue(p["requires_confirmation"])
                self.assertEqual(p["preview_local_time"], due.isoformat())
                self.assertEqual(p["payload"], {"text": "核对排班", "due_at": due.astimezone(timezone.utc).isoformat()})
        task = "核对一个半小时后的读数"
        p = propose("明天09:00提醒我" + task, now=self.now, tz=self.zone)
        self.assertEqual((p["payload"]["text"], p["preview_local_time"]), (task, "2095-04-12T09:00:00+08:00"))

    def test_invalid_ambiguous_or_unanchored_duration_is_not_proposed(self):
        for text in ("一小时九十分钟后提醒我核对排班", "提醒我零个半小时后核对排班",
                     "提醒我半分钟后核对排班", "提醒我一个半小时后左右核对排班",
                     "提醒我一个半小时后、两个半小时后核对排班", "提醒我一个半小时后或两个半小时后核对排班",
                     "提醒我一个半小时后的读数", "提醒我明天09:00核对排班，改到一个半小时后"):
            with self.subTest(text=text):
                result = propose(text, now=self.now, tz=self.zone)
                self.assertNotEqual(result["status"], "proposal")
                self.assertNotIn("payload", result)
        # A correction to the document name, not to delivery time.
        p = propose("明天09:00提醒我核对排班，改到一个半小时后的记录",
                    now=self.now, tz=self.zone)
        self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                         ("2095-04-12T09:00:00+08:00", "核对排班，改到一个半小时后的记录"))

    def test_http_countdown_is_anchored_to_source_and_cold_alarm_is_exactly_once(self):
        def call(port, route, body=None):
            code, data = request(port, route, body)
            self.assertEqual(code, 200, data)
            return data

        with TemporaryDirectory() as root:
            db = Path(root) / "synthetic.sqlite"
            with local_app(db) as port:
                thread = call(port, BASE + "/threads", {"title": "合成排班"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def preview(text):
                    return call(port, route, {"text": text, "timezone": "+08:00"})
                self.assertEqual(preview("提醒我一小时九十分钟后核对排班")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                p = preview("一个半小时后提醒我核对排班")["proposal"]
                created = datetime.fromisoformat(p["created_at"])
                due = created + timedelta(minutes=90)
                self.assertEqual(datetime.fromisoformat(p["payload"]["due_at"]), due)
                self.assertEqual(datetime.fromisoformat(p["preview_local_time"]), due)
                self.assertEqual(p["state"], "pending")
                self.assertEqual(call(port, BASE)["reminders"], [])
                receipt = call(port, route, {"id": p["id"], "decision": "approve"})["proposal"]["receipt"]
            with local_app(db) as port:
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], row["due_at"]),
                                 (receipt["reminder_id"], "核对排班", p["payload"]["due_at"]))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(due - timedelta(microseconds=1)), [])
                self.assertEqual(len(store.tick(due)), 1)
                self.assertEqual(store.tick(due), [])
                alert, = store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"], alert["message_id"]), (row["id"], p["message_id"]))
