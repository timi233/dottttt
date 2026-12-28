"""One-time notices after cold startup show actual record versus planned time."""
from contextlib import closing
from datetime import datetime, timezone
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, reminder_plan_clock
from assistant_store import AssistantStore, utc
from evidence.desktop import test_ordinary_memory_native as native

EARLY = "2001-04-20T08:30:00.000000+00:00"
LATE = "2002-04-20T08:30:00.000000+00:00"
CREATED = "2000-01-01T00:00:00.000000+00:00"
LABEL = "同名合成提醒"


def seed(db):
    """An actual persisted historical plan; only synthetic creation clock."""
    with closing(AssistantStore(db)) as store:
        with patch("assistant_store.utc", lambda value=None: utc(CREATED if value is None else value)):
            a,b,c = [store.schedule(LABEL,due) for due in (EARLY,LATE,LATE)]
            store.cancel_reminder(c["id"])
        # This actual scheduler transaction was already committed in the
        # synthetic previous lifetime. No record exists yet for the late one.
        previous, = store.tick(EARLY)
        assert previous["reminder_id"] == a["id"] and previous["created_at"] == EARLY
        assert [(row["id"],row["state"]) for row in store.reminders()] == [
            (a["id"],"fired"),(b["id"],"scheduled"),(c["id"],"cancelled")]
        assert store.alerts() == [previous]
        return a,b,c,previous


def durable(db):
    with closing(sqlite3.connect(db)) as sql:
        return (sql.execute("SELECT reminder_id,due_at,created_at,state FROM assistant_alerts ORDER BY due_at").fetchall(),
                sql.execute("SELECT id,state FROM assistant_reminders ORDER BY due_at,rowid").fetchall(),
                sql.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall())


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"),"actual native X11 required")
class NativeLateNoticeClock(unittest.TestCase):
    def test_cold_overdue_and_previous_on_time_differ_with_no_replay(self):
        db=Path(self.enterContext(TemporaryDirectory())).resolve()/"late.sqlite"
        a,b,c,previous=seed(db)
        before=datetime.now(timezone.utc)
        self.assertEqual(durable(db)[0],[(a["id"],EARLY,EARLY,"unread")])
        fixture=native.OrdinaryMemoryNative()
        real=AssistantAPI.request
        posts, stages, recorded = [], [], []
        fault=None

        def wire(api,path,data=None,**kw):
            if data is not None:
                posts.append(path)
            snapshot=real(api,path,data,**kw)
            if path==BASE and data is None:
                if fault=="backwards":
                    # A real current HTTP response, with the exact late row's
                    # recorded timestamp made impossible. Don't guess a time.
                    snapshot={**snapshot,"alerts":[{**row,"created_at":CREATED}
                        if row.get("reminder_id")==b["id"] else row for row in snapshot["alerts"]]}
                elif fault=="missing-plan":
                    # The same-caption A plan cannot stand in for B.
                    snapshot={**snapshot,"reminders":[row for row in snapshot["reminders"] if row["id"]!=b["id"]]}
            return snapshot

        def selected(app,ident):
            frame,_,box,detail=app.panels["alerts"]
            app.tabs.select(frame)
            app.root.update_idletasks()
            self.assertTrue(box.winfo_viewable())
            index=[r["id"] for r in app.snapshot["alerts"]].index(ident)
            box.selection_clear(0,"end");box.selection_set(index)
            app.panel_detail("alerts")
            app.root.update_idletasks()
            self.assertTrue(detail.winfo_viewable())
            return box.get(index),detail.get("1.0","end-1c"),detail

        def check(app):
            alerts=app.snapshot["alerts"]
            self.assertEqual({r["reminder_id"] for r in alerts},{a["id"],b["id"]})
            on,=[r for r in alerts if r["reminder_id"]==a["id"]]
            late,=[r for r in alerts if r["reminder_id"]==b["id"]]
            self.assertEqual(on,previous)
            self.assertEqual(late["due_at"],LATE)
            self.assertGreaterEqual(datetime.fromisoformat(late["created_at"]),before)
            self.assertLessEqual(datetime.fromisoformat(late["created_at"]),datetime.now(timezone.utc))
            if recorded:
                self.assertEqual(late,recorded[0])
            else:
                recorded.append(late)
            onlabel,ontext,_=selected(app,on["id"])
            latelabel,latetext,detail=selected(app,late["id"])
            print("REAL COLD NOTICE DETAILS",repr([ontext,latetext]),flush=True)
            self.assertNotEqual(ontext,latetext)
            self.assertNotEqual(onlabel,latelabel)
            self.assertIn("2001-04-20",onlabel)
            self.assertIn("2002-04-20",latelabel)
            from tkinter import font
            box=app.panels["alerts"][2]
            metrics=font.Font(root=app.root,font=box.cget("font"))
            available=box.winfo_width()-2*(int(box.cget("highlightthickness"))+int(box.cget("borderwidth")))
            self.assertTrue(all(metrics.measure(label)<=available for label in (onlabel,latelabel)))
            for row,text,status in ((on,ontext,"与原计划同一时刻"),(late,latetext,"晚于原计划")):
                self.assertIn("通知记录："+status,text)
                self.assertIn("原计划时间（本机）："+reminder_plan_clock(row["due_at"])[0],text)
                self.assertIn("通知记录时间（本机）："+reminder_plan_clock(row["created_at"])[0],text)
                self.assertIn("不代表送达、已读或事项完成",text)
            self.assertEqual(posts,[])
            self.assertEqual(durable(db)[0],[(a["id"],EARLY,EARLY,"unread"),
                                            (b["id"],LATE,late["created_at"],"unread")])
            self.assertEqual(durable(db)[1],[(a["id"],"fired"),(b["id"],"fired"),(c["id"],"scheduled")])
            self.assertEqual(durable(db)[2],[(c["id"],)])
            _,_,detail=selected(app,late["id"])
            # Real minimum window: the title, status and both local clock
            # lines must be readable without an unintended clipped line.
            for number in (1,3,4,5):
                for index in (f"{number}.0",f"{number}.end -1c"):
                    line=detail.dlineinfo(index)
                    self.assertIsNotNone(line,f"notice clock clipped at {index}")
                    x,y,w,h,_=line
                    self.assertGreaterEqual(min(x,y),0)
                    self.assertLessEqual(x+w,detail.winfo_width())
                    self.assertLessEqual(y+h,detail.winfo_height())

        def drive(app):
            nonlocal fault
            if not app.snapshot or "snapshot" in app.active:
                return False
            if not stages:
                app.root.geometry("700x500")
                app.root.update_idletasks()
                self.assertEqual((app.root.winfo_width(),app.root.winfo_height()),(700,500))
                check(app)
                fault="backwards";stages.append("bad");app.refresh(True);return False
            if stages[-1] in ("bad","missing"):
                _,text,_=selected(app,recorded[0]["id"])
                self.assertIn("提醒时间待核对",text)
                self.assertNotIn("通知记录：晚于原计划",text)
                self.assertIn("通知记录：与原计划同一时刻",selected(app,previous["id"])[1])
                if stages[-1]=="bad":
                    fault="missing-plan";stages.append("missing")
                else:
                    fault=None;stages.append("good")
                app.refresh(True);return False
            check(app)
            return True

        def reopen(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            check(app)
            return True

        with patch.object(AssistantAPI,"request",wire):
            try:
                fixture.run_app(db,drive)
                fixture.run_app(db,reopen)
            finally:
                gc.collect()
        self.assertEqual(posts,[])
