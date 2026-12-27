"""Independent everyday bilingual recurrence previews and explicit local creation."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError

from assistant_proposal import propose
from assistant_store import AssistantStore, utc
from test_proposal_http import BASE, local_app, request

NOW=datetime(2026,3,6,9,5,tzinfo=timezone(timedelta(hours=8)))
CHINA=timezone(timedelta(hours=8))
CASES=(
    ('每个星期五的下午三点半提醒我整理周报','整理周报','15:30',4),
    ('提醒我每个周一在09:05核对清单','核对清单','09:05',0),
    ('每一天08:10提醒我整理书桌','整理书桌','08:10',None),
    ('Remind me every Friday at 3:30 pm to review the report','review the report','15:30',4),
    ('Please remind me at 7 AM every day to drink water.','drink water','07:00',None),
    ('Every Sunday at 00:15, remind me to tidy the desk','tidy the desk','00:15',6),
    ('Could you remind me daily at 12 p.m. to read a chapter?','read a chapter','12:00',None),
    ('Remind me every Monday at 12 AM to review the list','review the list','00:00',0),
    ('Remind me daily at 14:05 to test the build','test the build','14:05',None),
    ('Remind me every Friday at 15:30 to review the weekly report','review the weekly report','15:30',4),
)


class NaturalRecurring(unittest.TestCase):
    def test_exact_preview_only_and_common_bilingual_order(self):
        for raw,task,minute,weekday in CASES:
            with self.subTest(raw=raw):
                doc=propose(raw,now=NOW,tz=CHINA)
                self.assertEqual((doc["status"],doc.get("reason")),("clarify","recurrence_rule_preview"))
                self.assertEqual(doc.get("recurring_preview"),dict(text=task,zone="UTC+08:00",minute=minute,weekday=weekday))
                self.assertIn("未安排",doc["message"]);self.assertIn("重启",doc["message"])
                self.assertNotIn("proposal",doc);self.assertNotIn("payload",doc)

    def test_unsupported_ambiguous_external_or_qualified_never_prefilled_or_proposed(self):
        for raw in (
             'Remind me every Friday at 3 to review the report',
             'Remind me every Friday at 13 PM to review the report',
             'Remind me every Friday at 9:60 to review the report',
             'Remind me every Friday at 24:00 to review the report',
             'Remind me every other Friday at 09:00 to read',
             'Remind me every weekday at 09:00 to read',
             'Remind me monthly at 09:00 to read',
             'Remind me every Friday at 09:00 UTC to read',
             'Remind me every Friday at 09:00 to read until next month',
             'Remind me daily at 09:00 to read for the next 7 days',
             'Remind me daily at 09:00 to read 3 times',
             'Remind me every Friday at 09:00 to read except holidays',
             'Remind me every Friday at 09:00 to read at 10:30 instead',
             'Remind me every Friday at 09:00 to send email',
             'Remind me every Friday at 09:00 to email Alice',
             'Remind me every Friday at 09:00 to check the report next week',
             'Remind me every Friday at 09:00 to review the weekly report daily',
             'Remind me every FRİDAY at 09:00 to review the report',
             'Remind me every Friday at 09:00 to read and remind me at 10 AM',
             'Do not remind me every Friday at 09:00 to read',
             'She said remind me every Friday at 09:00 to read',
             '每个星期五上午九点或十点提醒我整理周报',
             '每一天08:10提醒我整理书桌，只持续一周',
             '每个星期五上午九点提醒我整理周报直到月底',
             '每天08:00提醒我阅读，到周末为止'):
            with self.subTest(raw=raw):
                doc=propose(raw,now=NOW,tz=CHINA)
                self.assertNotIn("recurring_preview",doc)
                self.assertNotEqual(doc["status"],"proposal")

    def test_unrelated_names_still_literal_one_time_actions(self):
        text='明天09:00提醒我核对每个星期五的周报'
        result=propose(text,now=NOW,tz=CHINA)
        self.assertEqual(result["status"],"proposal")
        self.assertEqual(result["payload"]["text"],'核对每个星期五的周报')
        english=propose('Remind me tomorrow at 09:00 to review the daily report',now=NOW,tz=CHINA)
        self.assertEqual(english["status"],"abstain")
        self.assertNotIn("recurring_preview",english)

    def test_exact_region_and_offset_never_guessed_from_english_or_calendar(self):
        result=propose(CASES[3][0],now=NOW,tz=timezone(timedelta(hours=-3,minutes=-30)))
        self.assertEqual(result["recurring_preview"]["zone"],"UTC-03:30")
        try:zone=ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:self.skipTest("installed region timezone required")
        result=propose("Remind me every Sunday at 2:30 AM to read",now=NOW,tz=zone)
        self.assertEqual(result["recurring_preview"]["zone"],"America/New_York")
        self.assertIn("跳过",result["message"]);self.assertIn("第一次",result["message"])


class RealNaturalRule(unittest.TestCase):
    def test_exact_weekday_and_first_local_occurrence_after_explicit_enable(self):
        # The preview is not an activation-time promise. Using the actual
        # later explicit enable instant yields the scheduler's exact cut.
        doc=propose(CASES[3][0],now=NOW,tz=CHINA)
        spec=doc["recurring_preview"]
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"clock.sqlite"
            with closing(AssistantStore(path)) as store:
                self.assertEqual(store.recurring_rules()["rules"],[])
                epoch=store.recurring_rules()["epoch"]
                created=store.recurring_change(dict(op="create",id="a"*32,epoch=epoch,**spec),at=NOW)
                self.assertTrue(created["rule"]["active"])
                self.assertEqual(store.tick("2026-03-06T07:29:59+00:00"),[])
                due=store.tick("2026-03-06T07:30:00+00:00")
                self.assertEqual([(r["text"],r["due_at"]) for r in due],
                                 [("review the report",utc("2026-03-06T07:30:00+00:00"))])
                self.assertEqual(store.tick("2026-03-06T07:31:00+00:00"),[])
            with closing(AssistantStore(path)) as reopened:
                self.assertFalse(reopened.recurring_rules()["rules"][0]["active"])
                self.assertEqual(reopened.tick("2026-03-13T07:30:00+00:00"),[])

    def test_real_http_preview_only_then_explicit_create_restart_inert(self):
        with TemporaryDirectory() as tmp:
            db=Path(tmp)/"app.sqlite"
            with local_app(db) as port:
                tid=request(port,BASE+"/threads",{"title":"合成提醒"})[1]["id"]
                route=BASE+"/threads/"+tid+"/proposals"
                for raw,task,minute,weekday in CASES:
                    status,out=request(port,route,{"text":raw,"timezone":"+08:00"})
                    self.assertEqual((status,out.get("reason")),(200,"recurrence_rule_preview"))
                    self.assertEqual(out["recurring_preview"],dict(text=task,zone="UTC+08:00",minute=minute,weekday=weekday))
                spec=out["recurring_preview"]
                self.assertEqual(request(port,BASE+"/recurring")[1]["rules"],[])
                self.assertEqual(request(port,route)[1]["proposals"],[])
                self.assertEqual(request(port,BASE+"/threads/"+tid)[1]["messages"],[])
                self.assertEqual(request(port,BASE+"/recurring",spec)[0],400)
                with closing(sqlite3.connect(db)) as sqlite:
                    self.assertIsNone(sqlite.execute("SELECT name FROM sqlite_schema WHERE name='assistant_recurring_rules'").fetchone())
                epoch=request(port,BASE+"/recurring")[1]["epoch"]
                rule=request(port,BASE+"/recurring",{"op":"create","id":"b"*32,"epoch":epoch,**spec})[1]["rule"]
                self.assertTrue(rule["active"])
            with local_app(db) as port:
                state=request(port,BASE+"/recurring")[1]
                self.assertNotEqual(state["epoch"],epoch)
                rule,=state["rules"]
                self.assertFalse(rule["active"])
                self.assertEqual({key:rule[key] for key in spec},spec)
                self.assertEqual(request(port,BASE+"/threads/"+tid)[1]["messages"],[])
