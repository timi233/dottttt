"""A request for a second nudge must not create a one-alarm proposal."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class SecondNudge(TestCase):
    def test_extra_delivery_is_not_a_single_instant(self):
        for tail in ("十分钟后再提醒一次", "没完成就再提醒一次", "若还没确认的话，再过半小时提醒我一次",
                     "隔半个小时再提醒一遍", "再提醒一下", "一个半小时以后再次提醒"):
            with self.subTest(tail=tail):
                p = propose("明天09:00提醒我核对清单，" + tail,
                            now=datetime(2027, 1, 1, tzinfo=timezone.utc), tz=timezone.utc)
                self.assertEqual((p["status"], p["reason"]), ("clarify", "extra_nudge_requires_time"))
                self.assertNotIn("payload", p)

    def test_task_words_and_single_nudge_do_not_become_a_schedule(self):
        cases = (("核对清单，只提醒一次", "核对清单"),
                 ("核对清单，仅提醒我１次即可", "核对清单"),
                 ("核对清单，没完成就再检查一次", "核对清单，没完成就再检查一次"),
                 ("核对十分钟后再提醒一次的测试记录", "核对十分钟后再提醒一次的测试记录"),
                 ("核对清单，十分钟后再提醒一次的记录", "核对清单，十分钟后再提醒一次的记录"))
        for raw, body in cases:
            with self.subTest(raw=raw):
                p = propose("明天09:00提醒我" + raw, now=datetime(2027, 1, 1, tzinfo=timezone.utc), tz=timezone.utc)
                self.assertEqual(p["payload"], {"text": body, "due_at": "2027-01-02T09:00:00+00:00"})
                self.assertTrue(p["requires_confirmation"])

    def test_http_correction_has_one_receipt_across_restart(self):
        def call(port, path, data=None):
            status, r = request(port, path, data)
            self.assertEqual(status, 200, r)
            return r

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            with local_app(db) as port:
                t = call(port, BASE + "/threads", {"title": "合成验收"})["id"]
                route = f"{BASE}/threads/{t}/proposals"
                def draft(tail):
                    return call(port, route, {"text": "明天09:00提醒我核对清单，" + tail, "timezone": "+08:00"})
                for clause in ("十分钟后再提醒一次", "没完成就再提醒一次"):
                    self.assertEqual(draft(clause)["reason"], "extra_nudge_requires_time")
                self.assertEqual(call(port, route)["proposals"], [])
                p = draft("只提醒一次")["proposal"]
                self.assertEqual(p["payload"]["text"], "核对清单")
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": p["id"], "decision": "approve"}
                saved = call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"], saved)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (saved["receipt"]["reminder_id"], "核对清单", datetime.fromisoformat(p["preview_local_time"])))
