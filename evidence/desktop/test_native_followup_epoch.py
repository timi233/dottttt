"""A restored SQLite following a completed follow-up has its own unread alerts."""
from contextlib import closing
from datetime import datetime, timedelta
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import sqlite3
import socket
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE, local_to_utc
from assistant_store import AssistantStore
from server import Handler
from test_task_alerts import running_httpd
from windows_launcher import InstalledWindow, _clear_owned_timers

ROUTE=BASE+"/followups"


class NativeFollowupEpoch(unittest.TestCase):
    def scenario(self, mode):
        import tkinter as tk
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest("private display required")
        app=frame=box=button=None
        posted,release_post,old_read,release_read,outage=(Event() for _ in range(5))

        def until(done):
            end=monotonic()+7
            while monotonic()<end:
                root.update()
                if done():
                    return
                sleep(.005)
            self.fail("native follow-up did not settle")

        try:
            with TemporaryDirectory() as folder, running_httpd(Path(folder)/"active.sqlite") as srv:
                local=AssistantAPI(srv.server_port)
                original=srv.assistant
                when=(datetime.now()+timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
                due=datetime.fromisoformat(local_to_utc(when)).isoformat(timespec="microseconds")
                text,step="同名合成跟进","核对原事项"
                sibling=local.request(ROUTE,{"text":text,"next_step":step,"due_at":due})
                if mode!="cached":
                    target=local.request(ROUTE,{"text":text,"next_step":step,"due_at":due})
                    original.store.tick(datetime.fromisoformat(due)+timedelta(days=1))
                writes,replies=[],[]
                replacement=None
                hold_get=False
                real_handle,real_reply=ServiceAPI.handle,Handler.reply
                def observe(api,method,path,payload=None):
                    if api in (original,replacement) and method=="POST" and path==ROUTE:
                        writes.append((api._memory_create_epoch,dict(payload)))
                    return real_handle(api,method,path,payload)
                def reply(handler,status,body,html=False):
                    if handler.server is srv:
                        if handler.command=="POST" and handler.path==ROUTE and (
                                "completed_at" in body or "error" in body):
                            replies.append(status)
                            if mode in ("late","lost") and not posted.is_set():
                                posted.set()
                                if not release_post.wait(16):
                                    raise AssertionError("old completion receipt not released")
                                if mode=="lost":
                                    handler.connection.shutdown(socket.SHUT_RDWR)
                                    handler.close_connection=True
                                    return
                        if handler.command=="GET" and handler.path==BASE:
                            if (mode=="cached" and hold_get and not old_read.is_set() and status==200
                                    and body.get("memory_create_epoch")==original._memory_create_epoch):
                                old_read.set()
                                if not release_read.wait(16):
                                    raise AssertionError("old overview not released")
                            elif outage.is_set():
                                status,body=503,{"error":"合成恢复概览暂时不可用"}
                    return real_reply(handler,status,body,html)

                with patch.object(ServiceAPI,"handle",observe),patch.object(Handler,"reply",reply):
                    app=InstalledWindow(root,local)
                    until(lambda:not app.active and app.snapshot)
                    frame,_,box,_=app.panels["followups"]
                    app.tabs.select(frame)
                    root.update()
                    def click(label):
                        child,=[b for parent in frame.winfo_children() for b in parent.winfo_children()
                                 if b.winfo_class()=="TButton" and b.cget("text")==label]
                        child.invoke()
                    def select(row):
                        i,=[i for i,r in enumerate(app.snapshot["followups"]) if r["id"]==row["id"]]
                        box.selection_clear(0,"end")
                        box.selection_set(i);box.activate(i)
                        box.event_generate("<<ListboxSelect>>")
                        root.update()
                        self.assertEqual(app.selected_record("followups"),row)
                    def complete():
                        answered=[]
                        def yes():
                            dialog=".__tk__messagebox"
                            if int(root.tk.call("winfo","exists",dialog)):
                                answered.append(True)
                                root.tk.call(dialog+".yes","invoke")
                            else:
                                root.after(5,yes)
                        root.after(5,yes)
                        click("完成所选")
                        self.assertEqual(answered,[True],"ordinary completion confirmation not shown")
                    if mode=="cached":
                        hold_get=True
                        # Normal button and actual create API; only synthetic
                        # input is supplied to the three native text dialogs.
                        with patch.object(app,"prompt_text",side_effect=[text,step]),patch.object(
                                app,"prompt_reminder_time",return_value=when):
                            click("新建跟进")
                        until(lambda:old_read.is_set() and "create-followup" not in app.active)
                        target,=[r for r in original.store.followups() if r["id"]!=sibling["id"]]
                        self.assertIn(target["id"],app._confirmed_followup_creates)
                        original.store.tick(datetime.fromisoformat(due)+timedelta(days=1))
                    select(target)
                    expected=original.store.alerts()
                    self.assertEqual(len(expected),2)
                    backup=Path(folder)/"restored.sqlite"
                    with original.store._lock,closing(sqlite3.connect(backup)) as db:
                        original.store._db.backup(db)
                    with closing(AssistantStore(backup)) as restored:
                        replacement=ServiceAPI(restored,actions=None,file_watch=None)
                        self.assertNotEqual(original._memory_create_epoch,replacement._memory_create_epoch)
                        def switch(*,poll=True):
                            srv.assistant=replacement
                            if poll:
                                app.refresh()
                                until(lambda:"snapshot" not in app.active and
                                      app.snapshot.get("memory_create_epoch")==replacement._memory_create_epoch)
                        def assert_restored():
                            self.assertEqual({r["id"] for r in app.snapshot["alerts"]},{r["id"] for r in expected},
                              "derived old completion swallowed an actual unread restored notice")
                            self.assertEqual({r["id"]:r["state"] for r in app.snapshot["followups"]},
                              {target["id"]:"open",sibling["id"]:"open"},
                              "old completed follow-up was displayed as done in restored workspace")
                            self.assertEqual(app.panels["alerts"][2].size(),2)
                            self.assertEqual(restored.alerts(),expected)
                        try:
                            if mode=="cached":
                                complete()
                                until(lambda:"change-followups" not in app.active and
                                      app._confirmed_followup_creates[target["id"]]["state"]=="done")
                                self.assertEqual(len(original.store.alerts()),1)
                                switch(poll=False)
                                release_read.set()
                                until(lambda:not app.active and
                                      app.snapshot.get("memory_create_epoch")==replacement._memory_create_epoch)
                                assert_restored()
                                self.assertEqual(len(writes),2)  # create once and complete once
                                self.assertIsNone(app.selected_record("followups"))
                                click("完成所选")
                                until(lambda:not app.active)
                                self.assertEqual(len(writes),2)
                                # The owner can deliberately choose a fresh
                                # current record; the old authority is not reused.
                                select(target);complete();until(lambda:not app.active)
                                self.assertEqual(writes[-1],(replacement._memory_create_epoch,
                                    {"id":target["id"],"complete":True,"epoch":replacement._memory_create_epoch}))
                                self.assertEqual(len(restored.alerts()),1)
                                self.assertEqual({r["reminder_id"] for r in restored.alerts()},{sibling["reminder_id"]})
                            elif mode=="late":
                                complete();until(posted.is_set)
                                self.assertEqual(len(original.store.alerts()),1)
                                switch()
                                outage.set();release_post.set()
                                until(lambda:"change-followups" not in app.active)
                                assert_restored()
                                self.assertNotIn("跟进已完成。",app.status.get())
                                self.assertEqual(len(writes),1)
                            elif mode=="lost":
                                complete();until(posted.is_set)
                                switch()
                                self.assertEqual(local.request(ROUTE,{"id":target["id"],"complete":True})["state"],"done")
                                release_post.set()
                                until(lambda:not app.active)
                                # A terminal row in the replacement proves its
                                # own current state, never the uncertain old POST.
                                self.assertIn(target["id"],app._unverified_followups)
                                self.assertEqual(next(r for r in app.snapshot["followups"] if r["id"]==target["id"])["state"],"done")
                                self.assertEqual({r["reminder_id"] for r in app.snapshot["alerts"]},{sibling["reminder_id"]})
                                app.refresh();until(lambda:not app.active)
                                self.assertIn(target["id"],app._unverified_followups)
                                self.assertEqual(len(writes),2)
                            else:
                                switch(poll=False)
                                complete()
                                until(lambda:not app.active)
                                assert_restored()
                                self.assertEqual(writes,[(replacement._memory_create_epoch,
                                   {"id":target["id"],"complete":True,"epoch":original._memory_create_epoch})])
                                self.assertEqual(len(original.store.alerts()),2)
                                self.assertEqual(replies,[400])
                                self.assertIn(target["id"],app._unverified_followups)
                        finally:
                            release_post.set();release_read.set()
                            outage.clear();srv.assistant=original
        finally:
            release_post.set();release_read.set()
            _clear_owned_timers(root)
            if app:
                app._release_native_view()
            root.destroy();app=frame=box=button=root=None
            gc.collect()

    def test_retained_completion_does_not_filter_new_workspace_notifications(self):
        self.scenario("cached")

    def test_delayed_old_completion_receipt_does_not_complete_restored_followup(self):
        self.scenario("late")

    def test_new_terminal_row_does_not_settle_an_uncertain_old_completion(self):
        self.scenario("lost")

    def test_unobserved_switch_does_not_complete_the_new_service_copy(self):
        self.scenario("unobserved")


if __name__=="__main__":
    unittest.main(verbosity=2)
