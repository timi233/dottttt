"""Actual Tk reminder cancellation cannot transfer to a restored service."""
from contextlib import ExitStack, closing
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import sqlite3
import sys
import unittest

from assistant_desktop import AssistantAPI, BASE, ClientError
from test_task_alerts import running_httpd
from windows_launcher import InstalledWindow, _clear_owned_timers

ROUTE=BASE+"/reminders"
TEXT="同名合成提醒，勿联系任何人"


class HeldDecisionClient(AssistantAPI):
    def __init__(self,port,mode):
        super().__init__(port)
        self.mode=mode
        self.committed,self.release=Event(),Event()
        self.decisions=[]
        self.receipt=None
        self.errors=[]

    def request(self,path,data=None):
        decision=path==ROUTE and data is not None and data.get("cancel") is True
        if decision:self.decisions.append((self.port,dict(data)))
        try:
            receipt=super().request(path,data)
        except ClientError as exc:
            if decision:self.errors.append(str(exc))
            raise
        if decision and len(self.decisions)==1 and self.mode in ("late","lost"):
            # The real old HTTP response/SQLite transaction has completed.
            # Hold only delivery to Tk, so the server can close cleanly.
            self.receipt=receipt;self.committed.set()
            if not self.release.wait(18):raise AssertionError("old actual receipt not released")
            if self.mode=="lost":raise ClientError("合成旧回执传输中断")
        return receipt


@unittest.skipUnless(sys.platform=="linux" and os.environ.get("DISPLAY"),"private Tk/X11 required")
class NativeReminderCancelEpoch(unittest.TestCase):
    def scenario(self,mode):
        import tkinter as tk
        root=tk.Tk()
        app=client=frame=box=None
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory())).resolve()
            active,backup,prior=folder/"active.sqlite",folder/"backup.sqlite",folder/"prior.sqlite"
            old_stack=stack.enter_context(ExitStack())
            old=old_stack.enter_context(running_httpd(active))
            local=AssistantAPI(old.server_port)
            before=local.request(BASE);old_epoch=before["memory_create_epoch"]
            target,sibling=[local.request(ROUTE,{"text":TEXT,"due_at":f"2099-07-0{day}T10:00:00Z"}) for day in (8,9)]
            seeded=local.request(BASE)["reminders"]
            target,sibling=seeded
            with old.assistant.store._lock,closing(sqlite3.connect(backup)) as copied:
                old.assistant.store._db.backup(copied)
            self.assertFalse(active.samefile(backup))
            client=HeldDecisionClient(old.server_port,mode)
            new=None;new_epoch=None

            def pump(done):
                end=monotonic()+7
                while monotonic()<end:
                    root.update()
                    if done():return
                    sleep(.005)
                self.fail("native reminder control did not settle")

            def switch(poll):
                nonlocal new,new_epoch
                old_stack.close()
                os.replace(active,prior);os.replace(backup,active)
                self.assertFalse(active.samefile(prior))
                new=stack.enter_context(running_httpd(active))
                client.port=new.server_port
                scope=AssistantAPI(new.server_port).request(BASE)
                new_epoch=scope["memory_create_epoch"]
                self.assertNotEqual(new_epoch,old_epoch)
                self.assertEqual({r["id"]:r for r in scope["reminders"]},
                                 {r["id"]:r for r in (target,sibling)})
                if poll:
                    app.refresh()
                    pump(lambda:"snapshot" not in app.active and app.snapshot.get("memory_create_epoch")==new_epoch)

            def rows():
                return {r["id"]:r for r in app.snapshot.get("reminders",[])}

            try:
                app=InstalledWindow(root,client)
                pump(lambda:not app.active and len(app.snapshot.get("reminders",[]))==2)
                frame,_,box,_=app.panels["reminders"]
                app.tabs.select(frame);root.update()
                def button(label):
                    found,=[b for child in frame.winfo_children() for b in child.winfo_children()
                            if b.winfo_class()=="TButton" and b.cget("text")==label]
                    return found
                def choose(row):
                    i,=[i for i,r in enumerate(app.snapshot["reminders"]) if r["id"]==row["id"]]
                    box.selection_clear(0,"end");box.selection_set(i);box.activate(i)
                    box.event_generate("<<ListboxSelect>>");root.update()
                    self.assertEqual(app.selected_record("reminders"),row)
                def confirm(before_yes=None):
                    answered=[];failure=[]
                    def drive():
                        dialog=".__tk__messagebox"
                        if int(root.tk.call("winfo","exists",dialog)):
                            try:
                                prompt=str(root.tk.call(dialog+".msg","cget","-text"))
                                self.assertIn(target["text"],prompt)
                                if before_yes:before_yes()
                                answered.append(True)
                                root.tk.call(dialog+".yes","invoke")
                            except BaseException as exc:
                                failure.append(exc)
                                root.tk.call(dialog+".no","invoke")
                        else:root.after(5,drive)
                    root.after(5,drive)
                    button("撤回所选").invoke()
                    if failure:raise failure[0]
                    self.assertEqual(answered,[True])

                choose(target)
                if mode in ("unobserved","observed"):
                    confirm(lambda:switch(mode=="observed"))
                    pump(lambda:not app.active)
                    actual={r["id"]:r for r in AssistantAPI(new.server_port).request(BASE)["reminders"]}
                    self.assertEqual(actual,{r["id"]:r for r in (target,sibling)},
                                     "old confirmation actually cancelled restored reminder")
                    if mode=="observed":
                        self.assertEqual(client.decisions,[])
                        self.assertIsNone(app.selected_record("reminders"))
                        app.refresh();pump(lambda:not app.active)
                        self.assertIsNone(app.selected_record("reminders"))
                        choose(target);confirm()
                        pump(lambda:not app.active)
                        self.assertEqual(client.decisions,[(new.server_port,{"id":target["id"],
                                                                              "cancel":True,"epoch":new_epoch})])
                        self.assertEqual(rows()[target["id"]]["state"],"cancelled")
                        self.assertEqual(rows()[sibling["id"]]["state"],"scheduled")
                    else:
                        self.assertEqual(client.decisions,[(new.server_port,{"id":target["id"],
                                                                              "cancel":True,"epoch":old_epoch})])
                        self.assertTrue(client.errors)
                else:
                    confirm()
                    pump(client.committed.is_set)
                    self.assertEqual(client.receipt["state"],"cancelled")
                    switch(True)
                    self.assertEqual(rows(),{r["id"]:r for r in (target,sibling)})
                    if mode=="lost":
                        self.assertEqual(AssistantAPI(new.server_port).request(ROUTE,
                            {"id":target["id"],"cancel":True})["state"],"cancelled")
                    client.release.set();pump(lambda:not app.active)
                    if mode=="late":
                        self.assertEqual(rows(),{r["id"]:r for r in (target,sibling)},
                                         "old success incorrectly replaced restored scheduled row")
                        self.assertNotEqual(app.status.get(),"提醒已撤回。")
                    else:
                        # A definitely cancelled new record is not evidence
                        # about the old operation, even with identical ID/content.
                        self.assertEqual(len(app._unverified_reminders),1,
                                      "new terminal row incorrectly settled an unknown old cancellation")
                        self.assertEqual(rows()[target["id"]]["state"],"cancelled")
                        self.assertEqual(rows()[sibling["id"]]["state"],"scheduled")
                        app.refresh();pump(lambda:not app.active)
                        self.assertEqual(len(app._unverified_reminders),1)
                    self.assertEqual(len(client.decisions),1)
                with closing(sqlite3.connect(prior.as_uri()+"?mode=ro",uri=True)) as db:
                    cancelled=db.execute("SELECT reminder_id FROM assistant_reminder_cancellations").fetchall()
                    self.assertEqual(cancelled,[(target["id"],)] if mode in ("late","lost") else [])
            finally:
                if client:client.release.set()
                _clear_owned_timers(root)
                if app:app._release_native_view()
                root.destroy();app=client=frame=box=root=None
                gc.collect()

    def test_unobserved_restored_rule_cannot_be_cancelled_by_old_yes(self):
        self.scenario("unobserved")

    def test_observed_restored_plan_requires_new_explicit_selection(self):
        self.scenario("observed")

    def test_old_true_cancel_receipt_cannot_claim_new_plan_cancelled(self):
        self.scenario("late")

    def test_new_cancelled_plan_cannot_settle_old_unknown(self):
        self.scenario("lost")


if __name__=="__main__":
    unittest.main(verbosity=2)
