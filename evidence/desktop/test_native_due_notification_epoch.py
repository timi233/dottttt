"""A genuine due-notice selection and reply cannot transfer to a restored DB."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import sqlite3
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from server import Handler
from test_task_alerts import running_httpd
from windows_launcher import InstalledWindow, _clear_owned_timers


class NativeDueNotificationEpoch(unittest.TestCase):

    def scenario(self, mode):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("private display required")
        app = button = box = frame = None

        def pump(done):
            stop = monotonic() + 6
            while monotonic() < stop:
                root.update()
                if done():
                    return
                sleep(.005)
            self.fail("native notification did not settle")

        entered, release, outage, list_captured, release_list = (Event() for _ in range(5))
        try:
            with TemporaryDirectory() as folder, running_httpd(Path(folder) / "ordinary.sqlite") as srv:
                client = AssistantAPI(srv.server_port)
                now = datetime.now(timezone.utc)
                original = srv.assistant
                plans = [client.request(BASE+"/reminders", {"text":"同标题合成到期提醒",
                     "due_at":(now+timedelta(days=n)).isoformat()}) for n in (1,2)]
                original.store.tick(now+timedelta(days=3))
                notices = original.store.alerts()
                target, = [r for r in notices if r["reminder_id"] == plans[0]["id"]]
                sibling, = [r for r in notices if r["reminder_id"] == plans[1]["id"]]
                backup = Path(folder) / "restored.sqlite"
                with original.store._lock, closing(sqlite3.connect(backup)) as copied:
                    original.store._db.backup(copied)
                with closing(AssistantStore(backup)) as restored:
                    replacement = ServiceAPI(restored, actions=None, file_watch=None)
                    self.assertEqual(restored.alerts(), notices)
                    self.assertNotEqual(original._memory_create_epoch,replacement._memory_create_epoch)
                    writes, replies = [], []
                    real_handle, real_reply = ServiceAPI.handle, Handler.reply
                    def observe(api, method, path, payload=None):
                        if api in (original,replacement) and method == "POST" and path == BASE+"/alerts":
                            writes.append((api._memory_create_epoch, dict(payload)))
                        return real_handle(api,method,path,payload)
                    def reply(handler, status, body, html=False):
                        if handler.server is srv:
                            if handler.command == "POST" and handler.path == BASE+"/alerts":
                                replies.append(status)
                                if mode in ("late", "new_list_late"):
                                    entered.set()
                                    if not release.wait(15):
                                        raise AssertionError("old committed reply was not released")
                            if handler.command == "GET" and handler.path == BASE:
                                if (mode == "new_list_late" and handler.server.assistant is replacement
                                        and not list_captured.is_set() and status==200
                                        and body.get("memory_create_epoch")==replacement._memory_create_epoch):
                                    list_captured.set()
                                    if not release_list.wait(15):
                                        raise AssertionError("first restored overview was not released")
                                elif outage.is_set():
                                    status,body=503,{"error":"合成恢复列表暂时不可用"}
                        return real_reply(handler,status,body,html)

                    with patch.object(ServiceAPI,"handle",observe), patch.object(Handler,"reply",reply):
                        try:
                            app = InstalledWindow(root,client)
                            pump(lambda:not app.active and len(app.snapshot.get("alerts",[]))==2)
                            frame, _, box, _ = app.panels["alerts"]
                            app.tabs.select(frame)
                            root.update()
                            button, = [b for child in frame.winfo_children() for b in child.winfo_children()
                                       if b.winfo_class()=="TButton" and b.cget("text")=="标为已读"]

                            def choose(row):
                                i, = [i for i,r in enumerate(app.snapshot["alerts"]) if r["id"]==row["id"]]
                                box.selection_clear(0,"end")
                                box.selection_set(i)
                                box.activate(i)
                                box.event_generate("<<ListboxSelect>>")
                                root.update()
                                self.assertEqual(app.selected_record("alerts"),row)

                            def change_workspace(*, poll=True):
                                srv.assistant = replacement
                                if poll:
                                    app.refresh()
                                    pump(lambda:not "snapshot" in app.active and
                                         app.snapshot.get("memory_create_epoch")==replacement._memory_create_epoch)
                                    self.assertEqual(app.snapshot["alerts"],notices)

                            choose(target)
                            if mode=="late":
                                button.invoke()
                                pump(entered.is_set)
                                self.assertEqual(original.store.alerts(),[sibling])
                                change_workspace()
                                outage.set()
                                release.set()
                                pump(lambda:"change-alerts" not in app.active)
                                self.assertEqual(app.snapshot["alerts"],notices,
                                                 "late old acknowledgment hid unread in restored workspace")
                                self.assertEqual(box.size(),2)
                                self.assertNotIn("通知已标记为已读。",app.status.get())
                                self.assertEqual(replies,[200])
                                self.assertEqual([epoch for epoch,_ in writes],[original._memory_create_epoch])
                                self.assertEqual(restored.alerts(),notices)
                            elif mode=="new_list_late":
                                button.invoke()
                                pump(entered.is_set)
                                self.assertEqual(original.store.alerts(),[sibling])
                                change_workspace(poll=False)
                                app.refresh()
                                pump(list_captured.is_set)
                                release.set()
                                pump(lambda:"change-alerts" not in app.active)
                                self.assertEqual(app.snapshot["alerts"],[sibling])
                                # Now the stored response from the replacement
                                # arrives after the original successful ACK.
                                outage.set()
                                release_list.set()
                                pump(lambda:not app.active and
                                     app.snapshot.get("memory_create_epoch")==replacement._memory_create_epoch)
                                self.assertEqual(app.snapshot["alerts"],notices,
                                                 "old alert revision was mixed into replacement's first overview")
                                self.assertEqual(box.size(),2)
                                self.assertNotIn("通知已标记为已读。",app.status.get())
                                self.assertEqual(restored.alerts(),notices)
                                self.assertEqual(replies,[200])
                                self.assertEqual([epoch for epoch,_ in writes],[original._memory_create_epoch])
                            elif mode=="observed":
                                change_workspace()
                                button.invoke()
                                pump(lambda:not app.active)
                                self.assertEqual(writes,[],"old selected notice authorized a new workspace dismissal")
                                self.assertIsNone(app.selected_record("alerts"))
                                app.refresh()
                                pump(lambda:not app.active)
                                self.assertIsNone(app.selected_record("alerts"))
                                self.assertEqual(restored.alerts(),notices)
                                # Intentional fresh selection/activation must still work.
                                choose(target)
                                button.invoke()
                                pump(lambda:not app.active and len(app.snapshot["alerts"])==1)
                                self.assertEqual(restored.alerts(),[sibling])
                                self.assertEqual(original.store.alerts(),notices)
                                self.assertEqual([epoch for epoch,_ in writes],[replacement._memory_create_epoch])
                                self.assertEqual(replies,[200])
                            else:
                                change_workspace(poll=False)
                                button.invoke()
                                pump(lambda:not app.active)
                                self.assertEqual(restored.alerts(),notices,
                                                 "a bound stale selection mutated the not-yet-observed replacement")
                                self.assertEqual(original.store.alerts(),notices)
                                self.assertEqual(replies,[400])
                                self.assertEqual(writes,[(replacement._memory_create_epoch,
                                    {"id":target["id"],"dismiss":True,"epoch":original._memory_create_epoch})])
                        finally:
                            release.set()
                            release_list.set()
                            outage.clear()
                            srv.assistant=original
        finally:
            _clear_owned_timers(root)
            if app:
                app._release_native_view()
            root.destroy()
            app=button=box=frame=root=None
            gc.collect()

    def test_delayed_ack_is_not_receipt_for_recovered_workspace(self):
        self.scenario("late")

    def test_late_first_restored_overview_never_imports_old_ack(self):
        self.scenario("new_list_late")

    def test_observed_replacement_requires_explicit_new_notice_selection(self):
        self.scenario("observed")

    def test_unobserved_replacement_refuses_old_selected_notice(self):
        self.scenario("unobserved")


if __name__=="__main__":
    unittest.main(verbosity=2)
