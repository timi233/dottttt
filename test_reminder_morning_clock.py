"""An explicit spoken morning clock is a time, not part of a renamed task."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class MorningClock(TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2095, 4, 10, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_precise_morning_qualifies_clock_not_task_names(self):
        for text in ("提醒我明天下午三点取书，改到早晨八点",
                     "明天早晨 ０８：００ 提醒我取书",
                     "提醒我明天早晨八点取书"):
            with self.subTest(text=text):
                r = self.parse(text)
                self.assertEqual((r.get("preview_local_time"), r.get("payload", {}).get("text")),
                                 ("2095-04-11T08:00:00+08:00", "取书"))
                self.assertTrue(r["requires_confirmation"])
        r = self.parse("提醒我每周三早晨七点半取书").get("recurring_preview", {})
        self.assertEqual((r.get("weekday"), r.get("minute"), r.get("text")), (2, "07:30", "取书"))
        for title in ("早晨版资料夹", "早晨八号仓库", "早晨八点的资料夹"):
            r = self.parse("提醒我明天下午三点取书，改到" + title)
            self.assertEqual((r["preview_local_time"], r["payload"]["text"]),
                             ("2095-04-11T15:00:00+08:00", "取书，改到" + title))

    def test_uncertain_or_contradictory_revision_never_keeps_the_old_alarm(self):
        for when in ("早晨", "早晨八点左右", "早晨八点或九点", "早晨七、八点", "早晨大约八点",
                     "早晨十六点", "早晨八点PM"):
            with self.subTest(when=when):
                r = self.parse("提醒我明天下午三点取书，改到" + when)
                self.assertEqual(r["status"], "clarify")
                self.assertNotIn("payload", r)

    def test_corrected_alarm_confirmed_once_after_restart(self):
        def call(port, route, body=None):
            code, result = request(port, route, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "morning.sqlite"
            with local_app(db) as port:
                tid = call(port, BASE + "/threads", {"title": "合成取书"})["id"]
                route = f"{BASE}/threads/{tid}/proposals"
                def submit(t):
                    return call(port, route, {"text": "提醒我2095-04-11下午三点取书，改到" + t, "timezone": "+08:00"})
                self.assertEqual(submit("早晨十六点")["status"], "clarify")
                self.assertEqual(call(port, route)["proposals"], [])
                draft = submit("早晨八点")["proposal"]
                self.assertEqual((draft["preview_local_time"], draft["payload"]["text"]),
                                 ("2095-04-11T08:00:00+08:00", "取书"))
                self.assertEqual(call(port, BASE)["reminders"], [])
                decision = {"id": draft["id"], "decision": "approve"}
                saved = call(port, route, decision)["proposal"]
            with local_app(db) as port:
                self.assertEqual(call(port, route, decision)["proposal"], saved)
                row, = call(port, BASE)["reminders"]
                self.assertEqual((row["id"], row["text"], datetime.fromisoformat(row["due_at"])),
                                 (saved["receipt"]["reminder_id"], "取书", datetime(2095, 4, 11, tzinfo=timezone.utc)))
