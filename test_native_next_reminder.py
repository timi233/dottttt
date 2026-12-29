"""Upcoming one-time plan visibility without altering existing reminder rows."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, reminder_plan_clock
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

TEXT = "同名合成提醒"
NEXT = "2097-04-20T08:30:00.000000+00:00"
LATER = "2098-04-20T08:30:00.000000+00:00"


def seed_next(db):
    with closing(AssistantStore(db)) as store:
        history = [store.schedule(TEXT, (datetime(2001,1,1,tzinfo=timezone.utc)
                   + timedelta(days=index)).isoformat()) for index in range(16)]
        for row in history[1:]:
            store.cancel_reminder(row["id"])
        store.tick("2002-01-01T00:00:00+00:00")
        upcoming = [store.schedule(TEXT, due) for due in (NEXT,NEXT,LATER)]
        return history,upcoming


def durable_next(db):
    with closing(sqlite3.connect(db)) as sql:
        return tuple(sql.execute(query).fetchall() for query in (
           "SELECT id,state,due_at FROM assistant_reminders ORDER BY due_at,rowid",
           "SELECT reminder_id,cancelled_at FROM assistant_reminder_cancellations ORDER BY reminder_id",
           "SELECT reminder_id,state,due_at,created_at FROM assistant_alerts"))


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY"),"actual native X11 required")
class NativeNextReminder(unittest.TestCase):
    def test_history_hides_three_upcoming_and_external_cancellation_updates_summary(self):
        db=Path(self.enterContext(TemporaryDirectory())).resolve()/"next.sqlite"
        history,upcoming=seed_next(db)
        initial=durable_next(db)
        real=AssistantAPI.request
        posts,stages,epochs=[],[],[]
        fault=None

        def wire(api,path,data=None,**kw):
            if data is not None: posts.append(path)
            result=real(api,path,data,**kw)
            if path==BASE and data is None:
                if fault=="drop": raise ClientError("synthetic overview outage after completed read")
                if fault=="duplicate":
                    result={**result,"reminders":[*result["reminders"],result["reminders"][-1]]}
            return result

        def panel(app):
            frame,_,box,detail=app.panels["reminders"]
            app.tabs.select(frame)
            app.root.update_idletasks()
            self.assertTrue(box.winfo_viewable())
            return frame,box,detail

        def summary(app,count,due=None,tied=None):
            frame,box,detail=panel(app)
            self.assertEqual(list(box._row_ids),[item["id"] for item in history+upcoming]
                             if fault!="duplicate" else [item["id"] for item in history+upcoming]+[upcoming[-1]["id"]])
            labels=[w for w in frame.winfo_children() if w.winfo_class()=="TLabel" and w.winfo_viewable()]
            value="\n".join(str(w.cget("text")) for w in labels)
            print("REAL REMINDER PANEL SUMMARY",repr(value),flush=True)
            if count is None:
                self.assertIn("提醒状态待核对",value)
                self.assertNotIn("待触发 1 条",value)
                self.assertNotIn("最早计划",value)
            else:
                self.assertIn(f"待触发 {count} 条",value)
                self.assertIn("共 19 条",value)
                if due:
                    local,utc=reminder_plan_clock(due)
                    self.assertIn(local,value);self.assertIn(utc,value)
                    self.assertIn(f"同刻 {tied} 条",value)
                else:
                    self.assertNotIn("最早计划",value)
            from tkinter import font
            for w in labels:
                label_font=w.cget("font") or app.ttk.Style(w).lookup(w.cget("style") or "TLabel","font") or "TkDefaultFont"
                metrics=font.Font(root=app.root,font=label_font)
                print("CJK SUMMARY MEASURE",w.winfo_width(),[metrics.measure(line) for line in str(w.cget("text")).splitlines()],flush=True)
                self.assertTrue(all(metrics.measure(line)<=w.winfo_width() for line in str(w.cget("text")).splitlines()))
                self.assertLessEqual(w.winfo_rooty()+w.winfo_height(),app.root.winfo_rooty()+app.root.winfo_height())
                self.assertLessEqual(w.winfo_rootx()+w.winfo_width(),frame.winfo_rootx()+frame.winfo_width())
            self.assertEqual(app._earliest_reminder_button.instate(["disabled"]), not bool(count))
            self.assertTrue(detail.winfo_viewable())
            self.assertEqual(posts,[])
            return box

        def drive(app):
            nonlocal fault
            if not app.snapshot or "snapshot" in app.active:return False
            if not stages:
                app.root.geometry("700x500")
                frame,box,detail=panel(app)
                self.assertEqual((app.root.winfo_width(),app.root.winfo_height()),(700,500))
                visible=box.get(0,box.nearest(box.winfo_height()-3))
                self.assertTrue(visible and all("待提醒" not in row for row in visible))
                self.assertEqual(durable_next(db),initial)
                epochs.append(app.snapshot["memory_create_epoch"])
                print("REAL INITIAL FIRST VIEW",repr(visible),app.tabs.tab(frame,"text"),flush=True)
                summary(app,3,NEXT,2)  # red: no pending count or earliest clock visible
                index=box._row_ids.index(history[2]["id"])
                box.selection_clear(0,"end");box.selection_set(index);app.panel_detail("reminders")
                # Other explicit client; window sends zero POSTs.
                client=AssistantAPI(app.api.port)
                for row in upcoming[:2]:
                    result=real(client,BASE+"/reminders",{"id":row["id"],"cancel":True,"epoch":epochs[0]})
                    self.assertEqual(result["state"],"cancelled")
                stages.append("changed");app.refresh(True);return False
            if stages[-1]=="changed":
                box=summary(app,1,LATER,1)
                self.assertEqual(box._row_ids[box.curselection()[0]],history[2]["id"])
                fault="drop";stages.append("drop");app.refresh(True);return False
            if stages[-1]=="drop":
                summary(app,None)
                fault="duplicate";stages.append("duplicate");app.refresh(True);return False
            if stages[-1]=="duplicate":
                summary(app,None)
                fault=None;stages.append("recover");app.refresh(True);return False
            if stages[-1]=="recover":
                summary(app,1,LATER,1)
                client=AssistantAPI(app.api.port)
                result=real(client,BASE+"/reminders",{"id":upcoming[-1]["id"],"cancel":True,"epoch":epochs[0]})
                self.assertEqual(result["state"],"cancelled")
                stages.append("zero");app.refresh(True);return False
            summary(app,0)
            return True

        def reopen(app):
            if not app.snapshot or "snapshot" in app.active:return False
            self.assertNotEqual(app.snapshot["memory_create_epoch"],epochs[0])
            summary(app,0)
            return True

        fixture=native.OrdinaryMemoryNative()
        with patch.object(AssistantAPI,"request",wire):
            try:
                fixture.run_app(db,drive);fixture.run_app(db,reopen)
            finally:
                gc.collect()
        after=durable_next(db)
        # No scheduler replay, no GUI writes, no changed original clock.
        self.assertEqual(after[0],initial[0]);self.assertEqual(after[2],initial[2])
        self.assertEqual({row[0] for row in after[1]}-{row[0] for row in initial[1]},
                         {row["id"] for row in upcoming})
        self.assertEqual(posts,[])
