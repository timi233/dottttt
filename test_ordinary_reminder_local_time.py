"""Manual local-time reminders/follow-ups, including DST gaps and folds."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from assistant_desktop import AssistantAPI, BASE, local_to_utc


NY_GAP = "2099-03-08 02:30"
NY_FOLD = "2099-11-01 01:30"
NORMAL = "2099-06-01 10:00"


@contextmanager
def local_zone(name):
    # POSIX per-process TZ control only; never change the OS/user's timezone.
    old=os.environ.get("TZ")
    os.environ["TZ"]=name
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ",None)
        else:
            os.environ["TZ"]=old
        time.tzset()


def known_zone(test, name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        test.skipTest("existing timezone data unavailable")


def expected_utc(zone, value):
    return datetime.strptime(value,"%Y-%m-%d %H:%M").replace(tzinfo=zone).astimezone(timezone.utc).isoformat(timespec="seconds")


@unittest.skipUnless(hasattr(time,"tzset"),"POSIX per-process timezone fixture")
class OrdinaryLocalTime(unittest.TestCase):
    def test_dst_gap_and_fold_are_not_silently_normalized(self):
        for name,values in (("America/New_York",(NY_GAP,NY_FOLD)),
                            ("Australia/Lord_Howe",("2099-04-05 01:45","2099-10-04 02:15"))):
            known_zone(self,name)
            with local_zone(name):
                for value in values:
                    with self.subTest(zone=name,value=value):
                        with self.assertRaises(ValueError):
                            local_to_utc(value)

    def test_unique_future_time_preserved_in_utc_china_and_dst_zone(self):
        for name in ("UTC","Asia/Shanghai","America/New_York","Australia/Lord_Howe"):
            zone=known_zone(self,name)
            with local_zone(name):
                self.assertEqual(local_to_utc(NORMAL),expected_utc(zone,NORMAL))
        with local_zone("UTC"):
            for value in ("2000-01-01 10:00","2099-02-30 10:00"):
                with self.assertRaises(ValueError):
                    local_to_utc(value)


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "actual private X11 ordinary forms")
class NativeOrdinaryLocalTime(unittest.TestCase):
    def test_real_manual_dialogs_do_not_save_gap_fold_and_accept_unique_time(self):
        from evidence.desktop import test_ordinary_memory_native as native
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        import tkinter as tk
        loopback_only_linux()
        known_zone(self,"America/New_York")
        db=Path(self.enterContext(TemporaryDirectory(prefix="ordinary-local-clock-"))).resolve()/"synthetic.sqlite"
        ui=native.OrdinaryMemoryNative()
        real=AssistantAPI.request
        posts=[]; observations=[]; phase=0; pending=False
        scenarios=[("reminders",NY_GAP), ("reminders",NY_FOLD),
                   ("followups",NY_GAP),("followups",NY_FOLD),
                   ("reminders",NORMAL),("followups",NORMAL)]
        def record(api,path,data=None):
            if data and path in (BASE+"/reminders",BASE+"/followups") and "text" in data:
                posts.append((path,data.copy()))
            return real(api,path,data)
        def submit(app,kind,value):
            title="新建提醒" if kind=="reminders" else "新建跟进"
            inputs=[(title,"fixture explicit item")]
            if kind=="followups": inputs.append(("下一步","fixture next step"))
            inputs.append(("提醒时间",value))
            filled=[]; errors=[]; timer=None; field_error=None
            deadline=time.monotonic()+4
            def drive():
                nonlocal timer,field_error
                timer=None
                if not inputs:return
                expected,text=inputs[0]
                dialogs=[w for w in app.root.winfo_children() if isinstance(w,tk.Toplevel)]
                dialog=next((w for w in dialogs if w.title()==expected and w.winfo_viewable()),None)
                if dialog is None:
                    if time.monotonic()<deadline:
                        timer=app.root.after(10,drive);return
                    errors.append(AssertionError("real ordinary dialog did not appear"))
                    for w in dialogs:w.destroy()
                    return
                try:
                    dialog.entry.delete(0,"end");dialog.entry.insert(0,text)
                    filled.append(expected);inputs.pop(0)
                    if inputs:timer=app.root.after(10,drive)
                    dialog.ok()
                    if not inputs and kind=="reminders" and value!=NORMAL:
                        # Invalid ordinary reminder time stays in its actual
                        # editor for correction; capture that field's visible
                        # error, verify nothing was sent, and explicitly cancel.
                        self.assertTrue(dialog.winfo_exists(),"invalid time closed its editor")
                        self.assertEqual(dialog.entry.get(),value)
                        self.assertEqual(posts[last:],[])
                        field_error=dialog.feedback.cget("text")
                        dialog.update_idletasks()
                        self.assertTrue(dialog.feedback.winfo_viewable())
                        self.assertRegex(field_error,"不存在|重复|夏令时")
                        self.assertIn("提醒未保存",field_error)
                        dialog.cancel()
                    elif not inputs:
                        self.assertFalse(dialog.winfo_exists(),"final dialog did not close")
                except BaseException as exc:
                    errors.append(exc)
                    if dialog.winfo_exists():dialog.destroy()
            frame=app.panels[kind][0];app.tabs.select(frame)
            def stop():
                errors.append(AssertionError("real ordinary dialog did not settle"))
                for w in app.root.winfo_children():
                    if isinstance(w,tk.Toplevel):
                        w.destroy()
            timer=app.root.after(10,drive)
            watchdog=app.root.after(4000,stop)
            try:
                ui.click(frame,title)
            finally:
                app.root.after_cancel(watchdog)
                if timer is not None:app.root.after_cancel(timer)
            if errors:raise errors[0]
            self.assertEqual(filled,[title]+(["下一步"] if kind=="followups" else [])+["提醒时间"])
            return field_error
        last=0; field_error=None
        def driver(app):
            nonlocal phase,pending,last,field_error
            if not app.snapshot or app.active:return False
            if pending:
                kind,value=scenarios[phase]
                now=posts[last:]
                # Capture the actual HTTP POST (or absence) and UI outcome.
                observations.append((kind,value,[p[1]["due_at"] for p in now],field_error if field_error is not None else app.status.get()))
                pending=False;phase+=1
                if phase==len(scenarios):return True
            kind,value=scenarios[phase]
            last=len(posts)
            field_error=submit(app,kind,value)
            pending=True
            return False
        with local_zone("America/New_York"),patch.object(AssistantAPI,"request",record),patch(
                "server.ask_model",side_effect=AssertionError("no model")) as model:
            ui.run_app(db,driver)
            model.assert_not_called()
        # Verify *actual* ordinary form submissions, not just a conversion
        # helper. Each rejected local time must leave no durable plan/source.
        self.assertEqual([(kind,value,due) for kind,value,due,_ in observations],
            [(kind,value,[] if value!=NORMAL else ["2099-06-01T14:00:00.000000+00:00"]) for kind,value in scenarios])
        for _,value,_,status in observations:
            if value!=NORMAL:self.assertRegex(status,"不存在|重复|夏令时")
        with closing(sqlite3.connect(db)) as rows:
            self.assertEqual(rows.execute("SELECT due_at,state FROM assistant_reminders").fetchall(),
                             [("2099-06-01T14:00:00.000000+00:00","scheduled")]*2)
            self.assertEqual(rows.execute("SELECT count(*) FROM assistant_followups").fetchone()[0],1)
            self.assertEqual(rows.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0],0)
        # Ordinary service restart in a different synthetic host zone must
        # retain the saved absolute instants, not reinterpret old wall time.
        from test_task_alerts import running_service
        known_zone(self,"Asia/Shanghai")
        with local_zone("Asia/Shanghai"),running_service(db) as port:
            latest=AssistantAPI(port).request(BASE)
            self.assertEqual([(r["due_at"],r["state"]) for r in latest["reminders"]],
                             [("2099-06-01T14:00:00.000000+00:00","scheduled")]*2)
            row,=latest["followups"]
            self.assertEqual(row["due_at"],"2099-06-01T14:00:00.000000+00:00")
            self.assertEqual(latest["alerts"],[])


if __name__=="__main__":
    unittest.main()
