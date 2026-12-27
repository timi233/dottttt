"""Actual Tk approvals cannot transfer to a same-path restored SQLite service."""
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

ROUTE=BASE+"/actions"
TEXT="# 合成文件批准范围\n仅用于临时隔离验收。"


class HeldDecisionClient(AssistantAPI):
    def __init__(self,port,mode):
        super().__init__(port)
        self.mode=mode
        self.committed,self.release=Event(),Event()
        self.decisions=[]
        self.receipt=None
        self.errors=[]

    def request(self,path,data=None):
        decision=path==ROUTE and data is not None and "approve" in data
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
class NativeActionDecisionEpoch(unittest.TestCase):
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
            target,sibling=[local.request(ROUTE,{"title":"同名合成预览","text":TEXT}) for _ in range(2)]
            artifact=Path(target["destination"])
            self.assertFalse(artifact.parent.exists())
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
                self.fail("native approval control did not settle")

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
                self.assertEqual({r["id"]:r for r in scope["actions"]},
                                 {r["id"]:r for r in (target,sibling)})
                if poll:
                    app.refresh()
                    pump(lambda:"snapshot" not in app.active and app.snapshot.get("memory_create_epoch")==new_epoch)

            def rows():
                return {r["id"]:r for r in app.snapshot.get("actions",[])}

            try:
                app=InstalledWindow(root,client)
                pump(lambda:not app.active and len(app.snapshot.get("actions",[]))==2)
                frame,_,box,_=app.panels["actions"]
                app.tabs.select(frame);root.update()
                def button(label):
                    found,=[b for child in frame.winfo_children() for b in child.winfo_children()
                            if b.winfo_class()=="TButton" and b.cget("text")==label]
                    return found
                def choose(row):
                    i,=[i for i,r in enumerate(app.snapshot["actions"]) if r["id"]==row["id"]]
                    box.selection_clear(0,"end");box.selection_set(i);box.activate(i)
                    box.event_generate("<<ListboxSelect>>");root.update()
                    self.assertEqual(app.selected_record("actions"),row)
                def confirm(approve,before_yes=None):
                    answered=[];failure=[]
                    def drive():
                        dialog=".__tk__messagebox"
                        if int(root.tk.call("winfo","exists",dialog)):
                            try:
                                prompt=str(root.tk.call(dialog+".msg","cget","-text"))
                                self.assertIn(target["destination"],prompt)
                                if before_yes:before_yes()
                                answered.append(True)
                                root.tk.call(dialog+".yes","invoke")
                            except BaseException as exc:
                                failure.append(exc)
                                root.tk.call(dialog+".no","invoke")
                        else:root.after(5,drive)
                    root.after(5,drive)
                    button("批准并写入 / 重试" if approve else "拒绝写入").invoke()
                    if failure:raise failure[0]
                    self.assertEqual(answered,[True])
                choose(target)
                if mode in ("unobserved","observed"):
                    confirm(True,lambda:switch(mode=="observed"))
                    pump(lambda:not app.active)
                    actual={r["id"]:r for r in new.assistant.actions.list()}
                    self.assertEqual(actual,{r["id"]:r for r in (target,sibling)},
                                     "old confirmation actually changed restored approval state")
                    self.assertFalse(artifact.exists(),"old confirmation actually published a restored file")
                    if mode=="observed":
                        self.assertEqual(client.decisions,[])
                        self.assertIsNone(app.selected_record("actions"))
                        app.refresh();pump(lambda:not app.active)
                        self.assertIsNone(app.selected_record("actions"))
                        choose(target);confirm(True)
                        pump(lambda:not app.active)
                        self.assertEqual(client.decisions,[(new.server_port,{"id":target["id"],"binding":target["binding"],
                                                                              "approve":True,"epoch":new_epoch})])
                        self.assertEqual(artifact.read_bytes(),TEXT.encode())
                        self.assertEqual(rows()[target["id"]]["state"],"written")
                    else:
                        self.assertEqual(client.decisions,[(new.server_port,{"id":target["id"],"binding":target["binding"],
                                                                              "approve":True,"epoch":old_epoch})])
                        self.assertTrue(client.errors)
                else:
                    confirm(mode=="late")
                    pump(client.committed.is_set)
                    self.assertEqual(client.receipt["state"],"written" if mode=="late" else "rejected")
                    switch(True)
                    self.assertEqual(rows(),{r["id"]:r for r in (target,sibling)})
                    if mode=="lost":
                        self.assertEqual(AssistantAPI(new.server_port).request(ROUTE,
                            {"id":target["id"],"binding":target["binding"],"approve":False})["state"],"rejected")
                    client.release.set();pump(lambda:not app.active)
                    if mode=="late":
                        self.assertEqual(rows(),{r["id"]:r for r in (target,sibling)},
                                         "old successful file receipt replaced new service's pending row")
                        self.assertNotIn("已收到文件写入回执。",app.status.get())
                        self.assertEqual(artifact.read_bytes(),TEXT.encode())
                    else:
                        self.assertIn(target["id"],app._unverified_writes,
                                      "new terminal row incorrectly settled an unknown old decision")
                        self.assertEqual(rows()[target["id"]]["state"],"rejected")
                        self.assertEqual(rows()[sibling["id"]]["state"],"pending")
                        app.refresh();pump(lambda:not app.active)
                        self.assertIn(target["id"],app._unverified_writes)
                        self.assertFalse(artifact.exists())
                    self.assertEqual(len(client.decisions),1)
                with closing(sqlite3.connect(prior.as_uri()+"?mode=ro",uri=True)) as db:
                    state=db.execute("SELECT state FROM local_markdown_actions WHERE id=?",(target["id"],)).fetchone()[0]
                    self.assertEqual(state,{"late":"written","lost":"rejected"}.get(mode,"pending"))
            finally:
                if client:client.release.set()
                _clear_owned_timers(root)
                if app:app._release_native_view()
                root.destroy();app=client=frame=box=root=None
                gc.collect()

    def test_unobserved_replacement_during_real_confirmation_cannot_write(self):
        self.scenario("unobserved")

    def test_observed_replacement_during_real_confirmation_needs_fresh_selection(self):
        self.scenario("observed")

    def test_old_written_receipt_cannot_confirm_restored_pending_row(self):
        self.scenario("late")

    def test_new_rejected_row_cannot_settle_old_unknown_refusal(self):
        self.scenario("lost")


if __name__=="__main__":
    unittest.main(verbosity=2)
