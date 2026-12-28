"""Selected follow-up shows its exact linked reminder lifecycle in real Tk."""
from contextlib import closing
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

TITLE, STEP = "同名合成待办", "检查这份合成记录"
FUTURE, PAST = "2097-04-20T08:30:00+00:00", "2001-04-20T08:30:00+00:00"
ROUTE = BASE + "/reminders"


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual native Tk required")
class NativeFollowupPlanStatus(unittest.TestCase):
    def test_independent_cancel_fired_none_and_cold_reopen(self):
        db = Path(self.enterContext(TemporaryDirectory())).resolve() / "followup.sqlite"
        with closing(AssistantStore(db)) as store:
            a,b,c,d = [store.new_followup(TITLE, STEP, due) for due in (FUTURE,FUTURE,PAST,None)]
        fixture = native.OrdinaryMemoryNative()
        real = AssistantAPI.request
        posts, stage, rendered = [], [], []
        fault = None

        def wire(api, path, data=None, **kw):
            if data is not None:
                posts.append((path,data.copy()))
            result = real(api,path,data,**kw)
            if path == BASE and data is None:
                if fault == "drop":
                    raise ClientError("synthetic overview outage")
                if fault == "duplicate":
                    result = {**result,"reminders":[*result["reminders"],
                        next(r for r in result["reminders"] if r["id"]==b["reminder_id"])]}
            return result

        def current(app, item):
            frame, _, box, detail = app.panels["followups"]
            app.tabs.select(frame)
            app.root.update_idletasks()
            self.assertTrue(box.winfo_viewable())
            index = [r["id"] for r in app.snapshot["followups"]].index(item["id"])
            box.selection_clear(0,"end")
            box.selection_set(index)
            app.panel_detail("followups")
            app.root.update_idletasks()
            self.assertTrue(detail.winfo_viewable())
            visible=detail.get("1.0","end-1c")
            if "关联提醒：" in visible:
                # The current state and both clock labels are physically
                # visible at the minimum supported ordinary window.
                for index in ("3.0","3.end -1c",*(
                        ("4.0","4.end -1c","5.0","5.end -1c") if item["due_at"] is not None else ())):
                    line=detail.dlineinfo(index)
                    self.assertIsNotNone(line,f"linked plan details clipped at {index}")
                    x,y,width,height,_=line
                    self.assertGreaterEqual(min(x,y),0)
                    self.assertLessEqual(x+width,detail.winfo_width())
                    self.assertLessEqual(y+height,detail.winfo_height())
            return visible

        def check(app, cancelled):
            details = [current(app,item) for item in (a,b,c,d)]
            print("VISIBLE FOLLOWUP DETAILS",repr(details),flush=True)
            states = ["待触发","已撤回" if cancelled else "待触发","已触发","未设置提醒"]
            for item,text,status in zip((a,b,c,d), details, states):
                self.assertIn("关联提醒："+status,text)
                self.assertIn(TITLE,text)
                self.assertIn(STEP,text)
                if item["due_at"] is not None:
                    local, utc = reminder_plan_clock(item["due_at"])
                    self.assertIn(local,text)
                    self.assertIn(utc,text)
            if cancelled:
                self.assertNotEqual(details[0],details[1])
                self.assertIn("不会触发",details[1])
            self.assertEqual(posts,[])
            return details

        def drive(app):
            nonlocal fault
            if not app.snapshot or "snapshot" in app.active:
                return False
            if not stage:
                app.root.geometry("700x500")
                app.root.update_idletasks()
                self.assertEqual((app.root.winfo_width(),app.root.winfo_height()),(700,500))
                rendered.extend(current(app,item) for item in (a,b,c,d))
                self.assertEqual(posts,[])
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["reminders"]},
                                 {a["reminder_id"]:"scheduled",b["reminder_id"]:"scheduled",c["reminder_id"]:"fired"})
                # A second client uses the existing explicit cancellation. It
                # is not a GUI POST and does not complete either follow-up.
                external=AssistantAPI(app.api.port)
                receipt = real(external,ROUTE,{"id":b["reminder_id"],"cancel":True,
                                            "epoch":app.snapshot["memory_create_epoch"]})
                self.assertEqual(receipt["state"],"cancelled")
                stage.append("cancelled")
                app.refresh(True)
                return False
            if stage[-1] == "cancelled":
                self.assertEqual({r["id"]:r["state"] for r in app.snapshot["reminders"]},
                                 {a["reminder_id"]:"scheduled",b["reminder_id"]:"cancelled",c["reminder_id"]:"fired"})
                details=check(app,True) # actual red: the two future detail strings are identical
                self.assertIn("关联提醒：待触发",rendered[1])
                self.assertNotEqual(rendered[1],details[1])
                # Leave this exact target selected when a real read fails.
                current(app,b)
                fault = "drop"
                stage.append("outage")
                app.refresh(True)
                return False
            if stage[-1] == "outage":
                self.assertFalse(app._intro_snapshot_ok)
                detail=app.panels["followups"][3].get("1.0","end-1c")
                self.assertIn("关联提醒：状态待核对",detail)
                self.assertNotIn("关联提醒：已撤回",detail)
                fault = "duplicate"
                stage.append("ambiguous")
                app.refresh(True)
                return False
            if stage[-1] == "ambiguous":
                self.assertTrue(app._intro_snapshot_ok)
                self.assertIn("关联提醒：状态待核对",current(app,b))
                self.assertIn("关联提醒：待触发",current(app,a))
                fault = None
                stage.append("recover")
                app.refresh(True)
                return False
            check(app,True)
            return True

        def reopen(app):
            if not app.snapshot or "snapshot" in app.active:
                return False
            check(app,True)
            return True

        with patch.object(AssistantAPI,"request",wire):
            try:
                fixture.run_app(db,drive)
                fixture.run_app(db,reopen)
            finally:
                gc.collect()
        self.assertEqual(posts,[])
        with closing(sqlite3.connect(db)) as sql:
            self.assertEqual(dict(sql.execute("SELECT id,state FROM assistant_followups")),
                             {item["id"]:"open" for item in (a,b,c,d)})
            self.assertEqual(sql.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall(),
                             [(b["reminder_id"],)])
            self.assertEqual(sql.execute("SELECT reminder_id,state FROM assistant_alerts").fetchall(),
                             [(c["reminder_id"],"unread")])
            self.assertEqual(sql.execute("SELECT count(*) FROM assistant_reminders").fetchone()[0],3)
