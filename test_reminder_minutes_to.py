"""Spoken minutes to an hour must not become a later alarm or part of its title."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from test_proposal_http import BASE, local_app, request


class MinutesTo(TestCase):
    def parse(self, text):
        return propose(text, now=datetime(2027, 1, 1, tzinfo=timezone.utc),
                       tz=timezone(timedelta(hours=8)))

    def test_named_hour_is_the_end_not_start_of_the_interval(self):
        for raw, expected in (("提醒我明天下午三点差一刻取书", "14:45"),
                              ("明天下午３点差５分钟提醒我取书", "14:55"),
                              ("提醒我明天中午十二点差一刻钟取书", "11:45"),
                              ("提醒我明天上午九点取书，改到下午三点差五分钟", "14:55")):
            with self.subTest(raw=raw):
                p = self.parse(raw)
                self.assertEqual((p.get("preview_local_time"), p.get("payload", {}).get("text")),
                                 (f"2027-01-02T{expected}:00+08:00", "取书"))
                self.assertTrue(p["requires_confirmation"])
        r = self.parse("提醒我每周三下午三点差十分钟取书")["recurring_preview"]
        self.assertEqual((r["weekday"], r["minute"], r["text"]), (2, "14:50", "取书"))

    def test_ambiguous_or_unrepresentable_clock_has_no_preview(self):
        for tail in ("凌晨十二点差五分钟", "下午三点差60分钟", "下午三点差零分钟",
                     "下午三点差几分钟", "下午三点差十来分钟", "下午三点差不到五分钟",
                     "下午三点差半分钟", "下午三点差五分钟二十秒", "下午三点差五分", "下午三点差五分钟左右",
                     "下午三点差一刻的录像"):
            with self.subTest(tail=tail):
                r = self.parse("提醒我明天" + tail + "取书")
                self.assertEqual(r["status"], "clarify")
                self.assertNotIn("payload", r)
                self.assertNotIn("recurring_preview", r)
        for tail, body in (("，差五分钟的录像", "差五分钟的录像"), ("差旅资料核对", "差旅资料核对")):
            p = self.parse("提醒我明天下午三点" + tail)
            self.assertEqual((p["preview_local_time"], p["payload"]["text"]),
                             ("2027-01-02T15:00:00+08:00", body))

    def test_http_preview_confirm_once_and_reopen(self):
        def call(p, route, body=None):
            code, result = request(p, route, body)
            self.assertEqual(code, 200, result)
            return result
        with TemporaryDirectory() as td:
            db = Path(td) / "test.sqlite"
            with local_app(db) as p:
                thread = call(p, BASE + "/threads", {"title": "合成取书"})["id"]
                route = f"{BASE}/threads/{thread}/proposals"
                def submit(clock):
                    return call(p, route, {"text": f"提醒我2095-04-11{clock}取书", "timezone": "+08:00"})
                self.assertEqual(submit("凌晨十二点差一刻")["status"], "clarify")
                self.assertEqual(call(p, route)["proposals"], [])
                proposal = submit("下午三点差一刻")["proposal"]
                self.assertEqual(proposal["preview_local_time"], "2095-04-11T14:45:00+08:00")
                self.assertEqual(call(p, BASE)["reminders"], [])
                decision = {"id": proposal["id"], "decision": "approve"}
                saved = call(p, route, decision)["proposal"]
            with local_app(db) as p:
                self.assertEqual(call(p, route, decision)["proposal"], saved)
                row, = call(p, BASE)["reminders"]
                self.assertEqual((row["id"], row["due_at"], row["text"]),
                                 (saved["receipt"]["reminder_id"], "2095-04-11T06:45:00.000000+00:00", "取书"))
