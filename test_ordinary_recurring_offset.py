"""Ordinary fixed-offset scheduling; the clock and tzdata absence are controlled."""
from contextlib import closing
from pathlib import Path
from datetime import datetime, timedelta
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

from assistant_store import AssistantStore, utc
from test_ordinary_recurring import create, running, ROUTE, ID
from test_proposal_http import request


class FixedOffsetRules(unittest.TestCase):
    def test_fixed_offsets_obey_minutes_civil_weekday_and_magnitude_bounds(self):
        # Each local Monday clock is 00:10; UTC day can be Sunday or Monday.
        for zone, due in (("UTC+00:00", "2026-01-05T00:10"),
                          ("UTC-00:30", "2026-01-05T00:40"),
                          ("UTC+05:45", "2026-01-04T18:25"),
                          ("UTC-03:30", "2026-01-05T03:40"),
                          ("UTC+14:00", "2026-01-04T10:10"),
                          ("UTC-14:00", "2026-01-05T14:10")):
            with self.subTest(zone=zone), TemporaryDirectory() as root:
                with closing(AssistantStore(Path(root)/"db")) as store:
                    epoch=store.recurring_rules()["epoch"]
                    with patch("assistant_store.ZoneInfo", side_effect=AssertionError("fixed offset consulted tzdb")):
                        rule=store.recurring_change(create(epoch,zone=zone,weekday=0,minute="00:10"),
                                                    at="2026-01-04T00:00:00+00:00")["rule"]
                    self.assertEqual((rule["zone"],rule["active"]), (zone,True))
                    before=datetime.fromisoformat(due+":00+00:00")-timedelta(seconds=1)
                    self.assertEqual(store.tick(before),[])
                    self.assertEqual([r["due_at"] for r in store.tick(due+":00+00:00")],
                                     [utc(due+":00+00:00")])
                    self.assertEqual(store.recurring_rules()["rules"][0]["last_day"], "2026-01-05")
                    self.assertEqual(store.tick(due+":01+00:00"), [])
                    # July Monday has exactly the same offset; no local DST transition.
                    summer = due.replace("2026-01-04","2026-07-05").replace("2026-01-05","2026-07-06")+":00+00:00"
                    self.assertEqual([r["due_at"] for r in store.tick(summer)], [utc(summer)])

    def test_malformed_fixed_offset_never_migrates_workspace_or_creates_authority(self):
        with TemporaryDirectory() as root:
            db=Path(root)/"db"
            with closing(AssistantStore(db)) as store:
                epoch=store.recurring_rules()["epoch"]
                original=db.read_bytes()
                for zone in ("UTC+14:01","UTC-14:01","UTC+23:00","UTC+08:60",
                             "UTC+8:00","UTC+0800","UTC-00:00","GMT+08:00",
                             "UTC+０８:00","UTC＋08:00","UTC+08:00 ","+08:00"):
                    with self.subTest(zone=zone), self.assertRaises(ValueError):
                        store.recurring_change(create(epoch,zone=zone))
                self.assertEqual(store.recurring_rules()["rules"],[])
                self.assertEqual(store._recurring_active,{})
                self.assertEqual(db.read_bytes(),original)

    def test_missing_region_requires_explicit_fixed_offset_and_restart_reapproval(self):
        with TemporaryDirectory() as root:
            db=Path(root)/"db"
            clock=["2026-01-04T18:44:00+00:00"]
            with patch("assistant_store.utc", side_effect=lambda v=None: utc(clock[0] if v is None else v)), \
                 patch("assistant_store.ZoneInfo", side_effect=ZoneInfoNotFoundError("no tzdata installed")) as lookup:
                with running(db) as port:
                    old_epoch=request(port,ROUTE)[1]["epoch"]
                    # A region is never guessed from UI/runtime/host offset.
                    code, rejected=request(port,ROUTE,create(old_epoch,zone="Asia/Shanghai"))
                    self.assertEqual(code,400)
                    self.assertIn("UTC+08:00",rejected["error"])
                    self.assertFalse(request(port,ROUTE)[1]["rules"])
                    with closing(sqlite3.connect(db)) as con:
                        self.assertIsNone(con.execute("SELECT 1 FROM sqlite_schema WHERE name='assistant_recurring_rules'").fetchone())
                    spec=dict(zone="UTC+05:30",minute="00:15",weekday=0)
                    code, created=request(port,ROUTE,create(old_epoch,**spec))
                    self.assertEqual(code,200)
                    self.assertEqual(created["rule"]["zone"],"UTC+05:30")
                    self.assertTrue(created["rule"]["active"])
                    clock[0]="2026-01-04T18:45:00+00:00"
                    end=time.monotonic()+5
                    with closing(sqlite3.connect(db)) as con:
                        while not con.execute("SELECT 1 FROM assistant_alerts").fetchone() and time.monotonic()<end:
                            time.sleep(.02)
                        self.assertEqual(con.execute("SELECT due_at FROM assistant_reminders").fetchall(),[(utc(clock[0]),)])
                        self.assertEqual(con.execute("SELECT last_day FROM assistant_recurring_rules").fetchall(),[("2026-01-05",)])
                clock[0]="2026-07-05T18:46:00+00:00"
                with running(db) as port:
                    state=request(port,ROUTE)[1]
                    row,=state["rules"]
                    self.assertEqual((row["zone"],row["active"]),("UTC+05:30",False))
                    self.assertEqual(request(port,ROUTE,{"op":"start","epoch":old_epoch,"id":ID,"revision":row["revision"]})[0],400)
                    self.assertTrue(request(port,ROUTE,{"op":"start","epoch":state["epoch"],"id":ID,"revision":row["revision"]})[1]["rule"]["active"])
                    self.assertEqual(len(request(port,"/api/assistant")[1]["alerts"]),1)
                lookup.assert_called_once_with("Asia/Shanghai")
