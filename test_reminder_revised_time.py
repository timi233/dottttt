"""Only the reviewed corrected instant can become a one-off local reminder."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request


class RevisedTime(TestCase):
    zone = timezone(timedelta(hours=8))
    now = datetime(2095, 4, 11, 6, tzinfo=zone)

    def check(self, text):
        return propose(text, now=self.now, tz=self.zone)

    def test_exact_revisions_preserve_civil_date_and_literal_task(self):
        for text, local, task in (
                ("提醒我明天09:00核对排班，改到14:30", "12T14:30", "核对排班"),
                ("明天09:00提醒我核对排班；推迟至后天上午十点吧", "13T10:00", "核对排班"),
                ("明天09:00提醒我核对排班；提前到08:45", "12T08:45", "核对排班"),
                ("明天09:00提醒我核对排班，改到二楼会议室", "12T09:00", "核对排班，改到二楼会议室"),
                ("明天09:00提醒我核对改到14:30的申请表", "12T09:00", "核对改到14:30的申请表"),
                ("明天09:00提醒我查看附件，改到14:30的申请表", "12T09:00", "查看附件，改到14:30的申请表"),
        ):
            with self.subTest(text=text):
                plan=self.check(text)
                self.assertEqual(plan["status"], "proposal")
                self.assertEqual(plan["preview_local_time"], "2095-04-" + local + ":00+08:00")
                self.assertEqual(plan["payload"]["text"], task)

    def test_uncertain_direction_date_or_alternatives_dont_inherit_old_alarm(self):
        for clause in ("改到明天", "推迟到08:45", "提前到后天上午九点", "改为14:30或16:30",
                       "改到14:30，改到15:00", "改到下午", "改到23:00，提前十分钟提醒"):
            with self.subTest(clause=clause):
                plan=self.check("提醒我明天09:00核对排班，"+clause)
                self.assertEqual(plan["status"], "clarify")
                self.assertNotIn("payload", plan)

    def test_http_ambiguous_none_and_real_correction_reopens_and_ticks_once(self):
        def call(port, route, data=None):
            status, result=request(port, route, data)
            self.assertEqual(status, 200, result)
            return result
        old=datetime(2095, 4, 12, 23, 30, tzinfo=self.zone)
        new=datetime(2095, 4, 13, 0, 15, tzinfo=self.zone)
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"draft.sqlite"
            with local_app(db) as port:
                thread=call(port, BASE+"/threads", {"title":"合成排班"})["id"]
                route=f"{BASE}/threads/{thread}/proposals"
                def draft(s):
                    return call(port, route, {"text":"2095-04-12 23:30提醒我核对排班，推迟到"+s,
                                              "timezone":"+08:00"})
                self.assertEqual(draft("00:15")["status"], "clarify")  # cannot infer the following date
                self.assertEqual(call(port, route)["proposals"], [])
                p=draft("2095-04-13 00:15")["proposal"]
                self.assertEqual((p["payload"]["text"], p["payload"]["due_at"]), ("核对排班", utc(new)))
                self.assertEqual(call(port, BASE)["reminders"], [])
                rid=call(port, route, {"id":p["id"], "decision":"approve"})["proposal"]["receipt"]["reminder_id"]
            with local_app(db) as port:
                reminder,=call(port, BASE)["reminders"]
                self.assertEqual((reminder["id"],reminder["due_at"],reminder["text"]), (rid,utc(new),"核对排班"))
            with closing(AssistantStore(db)) as store:
                self.assertEqual(store.tick(old), [])
                self.assertEqual(len(store.tick(new)), 1)
                self.assertEqual(store.tick(new+timedelta(days=1)), [])
                alert,=store.thread_alerts(thread)
                self.assertEqual((alert["reminder_id"],alert["text"]), (rid,"核对排班"))
