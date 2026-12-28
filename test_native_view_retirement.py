"""Retire only a destroyed Tk view's result delivery, never local service work."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from evidence.desktop.native_dialog_test_support import recorded_native_dialog
from test_task_alerts import running_service


class NativeViewRetirement(TestCase):
    @contextmanager
    def window(self, port):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        try:
            app = AssistantWindow(root, AssistantAPI(port))
            root.update()
            self.assertTrue(root.winfo_viewable())
            yield root, app
        finally:
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()

    def wait(self, predicate, root=None):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            if root is not None:
                root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("native result delivery witness did not settle")

    def test_child_destroy_keeps_live_updates_but_root_destroy_drains_real_queued_reads(self):
        import tkinter as tk
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError("no model")):
            db = Path(folder) / "view.sqlite"
            with running_service(db) as port:
                control = AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title":"本机合成会话"})["id"]
                with self.window(port) as (root,app):
                    self.wait(lambda: app.chat_id == owner and not app.active, root)
                    control.chat(owner,"另一端保存的本机文字")
                    app.tick()
                    self.wait(lambda: bool(app.active) and app.inbox.qsize() == len(app.active))
                    count = app.inbox.qsize()
                    popup = tk.Toplevel(root)
                    popup.destroy()
                    del popup
                    self.assertEqual(app.inbox.qsize(), count)
                    self.wait(lambda: not app.active and "另一端保存的本机文字" in app.history.get("1.0","end"), root)
                    # Simulate the real seven-second tick immediately before
                    # closing. All HTTP reads have completed; the UI pump has
                    # not consumed the actual callbacks yet.
                    app.tick()
                    self.wait(lambda: bool(app.active) and app.inbox.qsize() == len(app.active))
                    self.assertGreaterEqual(app.inbox.qsize(), 4)
                    witness, view = ref(root), ref(app)
                    mailbox = app.inbox
                del root, app
                self.assertEqual(mailbox.qsize(), 0)
                self.assertIsNone(view(), "destroyed native view retained by its queued receipts")
                self.assertIsNone(witness(), "destroyed Tk parent retained by its queued receipts")
                self.assertEqual([m["text"] for m in control.request(thread_path(owner))["messages"] if m["role"]=="user"],
                                 ["另一端保存的本机文字"])

    def _hold_receipt(self, app, match, key):
        captured, posts = [], []
        entered, release, published = Event(), Event(), Event()
        api = app.api
        real = api.request
        mailbox = app.inbox
        real_put = mailbox.put
        def request(path, data=None, **kw):
            if data is not None:
                posts.append((path, data))
            result = real(path,data,**kw)
            if match(path,data):
                captured.append(result)
                entered.set()
                if not release.wait(15):
                    raise AssertionError("synthetic late receipt not released")
            return result
        def put(result):
            real_put(result)
            if result[0] == key:
                published.set()
        api.request = request
        mailbox.put = put
        return captured, posts, entered, release, published, mailbox

    def test_late_passive_http_reads_cannot_retain_destroyed_root_or_enter_new_window(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError("no model")):
            db = Path(folder) / "view.sqlite"
            with running_service(db) as port:
                control = AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title":"合成旧视图"})["id"]
                release = None
                try:
                    with self.window(port) as (root,app):
                        self.wait(lambda: app.chat_id==owner and not app.active, root)
                        captured, posts, entered, release, published, mailbox = self._hold_receipt(
                            app,lambda path,data:path==BASE and data is None,"snapshot")
                        app.tick()
                        self.assertTrue(entered.wait(5))
                        self.wait(lambda: app.inbox.qsize() == len(app.active)-1)
                        witness, view = ref(root), ref(app)
                    del root, app
                    # Capture any unexpected survivor on the owning thread so
                    # even a red fixture never deliberately finalizes Tcl on
                    # the held HTTP worker when we release it below.
                    survivor, survivor_view = witness(), view()
                    self.assertIsNone(survivor)
                    self.assertIsNone(survivor_view)
                    with self.window(port) as (new_root,new_app):
                        self.wait(lambda: new_app.chat_id==owner and not new_app.active,new_root)
                        self.assertTrue(new_root.winfo_viewable())
                        self.assertIsNot(new_app.inbox,mailbox)
                        release.set()
                        self.assertTrue(published.wait(5))
                        self.assertEqual(mailbox.qsize(),0)
                        self.assertFalse(posts)
                        self.assertEqual(len(captured),1)
                        control.chat(owner,"新窗口可正常读取")
                        new_app.tick()
                        self.wait(lambda: not new_app.active and "新窗口可正常读取" in new_app.history.get("1.0","end"),new_root)
                    del new_root,new_app
                finally:
                    if release is not None:
                        release.set()

    def test_completed_durable_create_receipt_dropped_on_close_and_cold_reopen_has_one_thread(self):
        with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError("no model")):
            db = Path(folder) / "view.sqlite"
            title = "本机合成已创建事项"
            release = None
            try:
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    with self.window(port) as (root,app):
                        self.wait(lambda: app.snapshot and not app.active, root)
                        self.assertFalse(app.thread_rows)
                        captured, posts, entered, release, published, mailbox = self._hold_receipt(
                            app,lambda path,data:path==BASE+"/threads" and data is not None,"create")
                        with recorded_native_dialog("tkinter.simpledialog.askstring", return_value=title) as chooser:
                            app.new_button.invoke()
                            self.assertEqual(chooser.call_count,1)
                        self.assertTrue(entered.wait(5))
                        self.assertEqual(len(captured),1)
                        ident = captured[0]["id"]
                        self.assertEqual([r["id"] for r in control.request(BASE)["threads"]],[ident])
                        self.assertIsNone(app.chat_id,"held receipt was not rendered as a confirmed thread")
                        self.assertEqual(posts,[(BASE+"/threads",{"title":title})])
                        witness, view = ref(root), ref(app)
                    del root,app
                    survivor, survivor_view = witness(), view()
                    self.assertIsNone(survivor)
                    self.assertIsNone(survivor_view)
                    release.set()
                    self.assertTrue(published.wait(5))
                    self.assertEqual(mailbox.qsize(),0)
                    self.assertEqual(posts,[(BASE+"/threads",{"title":title})])
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    with self.window(port) as (root,app):
                        self.wait(lambda: app.chat_id==ident and not app.active,root)
                        self.assertEqual([(r["id"],r["title"]) for r in app.thread_rows],[(ident,title)])
                        self.assertEqual(control.request(thread_path(ident))["messages"],[])
                        self.assertEqual(control.tasks(),[])
                    del root,app
            finally:
                if release is not None:
                    release.set()
