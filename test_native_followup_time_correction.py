"""Invalid reminder time in the ordinary follow-up form: local draft, not a write."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from evidence.desktop import test_ordinary_memory_native as native

TITLE, STEP = "合成演示清单", "逐项核对两份资料，签字栏留空"
BAD, GOOD = "2099-02-30 09:00", "2099-03-01 09:00"


def lifetime(folder, stage):
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
    loopback_only_linux()
    db = Path(folder) / "synthetic.sqlite"
    ui = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    posts = []
    def request(api, path, data=None, **kw):
        if data is not None:
            posts.append((path, data.copy()))
        return real(api, path, data, **kw)

    def form(app, inputs):
        # Enter, accept or cancel real Tk dialogs; record actual prefilled text.
        # The timeout only unlocks the test on an unexpected UI. No retry of a write.
        frame = app.panels["followups"][0]
        app.tabs.select(frame)
        seen, errors = [], []
        timer = None
        expected = list(inputs)
        def fill():
            nonlocal timer
            timer = None
            dialogs = [w for w in app.root.winfo_children()
                       if w.winfo_class()=="Toplevel" and hasattr(w, "entry") and w.winfo_viewable()]
            if not dialogs:
                timer = app.root.after(10, fill)
                return
            dialog, = dialogs
            try:
                title, initial, action = expected.pop(0)
                seen.append((dialog.title(), dialog.entry.get()))
                if (dialog.title(), dialog.entry.get()) != (title, initial):
                    errors.append(AssertionError(f"expected {(title, initial)!r}, found {seen[-1]!r}"))
                    dialog.cancel()
                    return
                if action is None:
                    dialog.cancel()
                    return
                if action != initial:
                    dialog.entry.delete(0, "end")
                    dialog.entry.insert(0, action)
                if expected:
                    timer = app.root.after(10, fill)
                dialog.ok()
            except Exception as exc:
                errors.append(exc)
                dialog.cancel()
        def timed_out():
            errors.append(AssertionError("ordinary follow-up editor did not complete"))
            for w in app.root.winfo_children():
                if w.winfo_class()=="Toplevel":
                    w.destroy()
        timer = app.root.after(10, fill)
        alarm = app.root.after(3500, timed_out)
        try:
            ui.click(frame, "新建跟进")
        finally:
            if timer is not None:
                app.root.after_cancel(timer)
            app.root.after_cancel(alarm)
        if errors:
            raise errors[0]
        ui.assertFalse(expected, seen)

    new = [("新建跟进","",TITLE),("下一步","",STEP),("提醒时间","",BAD)]
    ran = False
    def drive(app):
        nonlocal ran
        if not app.snapshot or app.active:
            return False
        if ran:
            return True
        ran = True
        if stage=="reopen":
            form(app, [("新建跟进","",None)])
        else:
            form(app, new)
            ui.assertEqual(posts, [])
            if stage=="correct":
                # Kill the assumption that a focus/refresh event submits a stored draft.
                ui.assertEqual(real(app.api, BASE)["followups"], [])
                form(app, [("新建跟进",TITLE,TITLE),("下一步",STEP,STEP+"。"),("提醒时间",BAD,GOOD)])
            elif stage=="cancel":
                form(app, [("新建跟进",TITLE,TITLE),("下一步",STEP,None)])
                form(app, [("新建跟进","",None)])
        return False

    with patch.object(AssistantAPI, "request", request):
        ui.run_app(db, drive)
    ui.assertEqual(len(posts), int(stage=="correct"))
    if posts:
        path, payload = posts[0]
        ui.assertEqual(path, BASE+"/followups")
        ui.assertEqual((payload["text"],payload["next_step"]), (TITLE,STEP+"。"))
        ui.assertEqual(payload["due_at"][:19], local_to_utc(GOOD)[:19])
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as con:
        rows = con.execute("SELECT f.text,f.next_step,f.due_at,r.due_at,r.state FROM assistant_followups f "
                           "JOIN assistant_reminders r ON r.id=f.reminder_id").fetchall()
        ui.assertEqual(rows, [(TITLE, STEP+"。",payload["due_at"], payload["due_at"],"scheduled")]
                       if stage=="correct" else [])
        for table,count in (("followups",int(stage=="correct")),("reminders",int(stage=="correct")),("alerts",0)):
            ui.assertEqual(con.execute("SELECT count(*) FROM assistant_"+table).fetchone()[0], count)
        ui.assertEqual(con.execute("SELECT count(*) FROM assistant_messages").fetchone()[0], 0)


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DOT_TEST_PARENT_NETNS") and os.getenv("DISPLAY"),
                     "requires private Linux loopback and actual Tk")
class FollowupTimeCorrection(unittest.TestCase):
    def test_revise_invalid_time_once_and_cancel_or_close_drops_unsent_form(self):
        for flow in (("correct",),("cancel",),("abandon","reopen")):
            with self.subTest(flow=flow), TemporaryDirectory() as tmp:
                for stage in flow:
                    p = subprocess.run([sys.executable,"-B",__file__,tmp,stage],
                                       capture_output=True,text=True,timeout=25)
                    self.assertEqual(p.returncode,0,p.stdout+p.stderr[-1400:])


if __name__=="__main__":
    lifetime(*sys.argv[1:]) if len(sys.argv)==3 else unittest.main()
