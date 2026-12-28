"""Exercise the ordinary reminder tab, native controls, real loopback and cold SQLite.
The fixture changes only synthetic text, response delivery, and the default-no dialog answer.
"""
from contextlib import closing
import gc
from pathlib import Path
import os
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

ROUTE = BASE + "/recurring"
LABEL = "核对本机合成资料"


class Wire:
    def __init__(self):
        self.posts, self.reads = [], []
        self.fault, self.read_target = None, None
        self.original = AssistantAPI.request

    def wrap(self, client, path, data=None):
        result = self.original(self.read_target if self.read_target and path==ROUTE and data is None else client,
                               path, data)
        if path == ROUTE:
            if data is None:
                self.reads.append(result["epoch"])
            else:
                self.posts.append(data.copy())
                if self.fault == "drop":
                    self.fault = None
                    raise ClientError("合成丢失回执")
                if self.fault == "wrong-id":
                    self.fault = None
                    return {**result, "rule": {**result["rule"], "id": "0"*32}}
        return result


@unittest.skipUnless(sys.platform in ("linux", "darwin") and (sys.platform=="darwin" or os.getenv("DISPLAY")),
                     "requires ordinary Unix desktop and real local service")
class NativeRules(unittest.TestCase):
    def setUp(self):
        self.fix = native.OrdinaryMemoryNative()
        self.db = Path(self.enterContext(TemporaryDirectory())).resolve() / "recurring.sqlite"
        self.wire = Wire()
        self.enterContext(patch.object(AssistantAPI, "request", new=lambda client, path, data=None:
                                      self.wire.wrap(client, path, data)))

    def run_ui(self, steps):
        pos = 0
        widgets = []
        def drive(app):
            nonlocal pos
            if not app.snapshot:
                return False
            if pos == 0:
                frame = app.panels["reminders"][0]
                app.tabs.select(frame)
                self.fix.click(frame, "周期提醒…")
                pos += 1
                return False
            view = app._recurring_rules_view
            if not widgets:
                # Weakrefs only: prove the owned Tcl interpreters and all
                # widgets of this actual launcher retire on their owner.
                widgets.extend((("application", ref(app)), ("recurring view", ref(view))))
                pending = [app.root]
                while pending:
                    widget = pending.pop()
                    widgets.append((widget.winfo_class(), ref(widget)))
                    pending.extend(widget.winfo_children())
                for name, item in vars(app).items():
                    if isinstance(item, app.tk.Variable):
                        widgets.append((name, ref(item)))
            if view.busy:
                return False
            steps[pos-1](app, view)
            pos += 1
            return pos > len(steps)
        try:
            self.fix.run_app(self.db, drive)
        finally:
            # The synthetic askyesno mocks record parent=Toplevel in _Call
            # cycles after the launcher destroys Tk and closes its service.
            # Drain those now on the creating thread, before another HTTP
            # worker's cyclic GC can finalize this retired interpreter.
            gc.collect()
        self.assertEqual(pos, len(steps)+1)
        self.assertTrue(widgets)
        self.assertEqual([name for name, witness in widgets if witness() is not None], [],
                         "destroyed native objects escaped their owner fixture")

    def create(self, app, v):
        self.assertTrue(v.window.winfo_viewable())
        self.assertEqual(v.list.get_children(), ())
        self.assertEqual(self.wire.posts, [])
        self.fix.click(v.window, "创建并启用")  # empty text rejected without transport
        self.assertEqual(self.wire.posts, [])
        v.text.insert(0, LABEL)
        v.day.current(3)  # Wednesday
        v.minute.delete(0, "end")
        v.minute.insert(0, "16:42")
        self.fix.click(v.window, "创建并启用")
        self.fix.click(v.window, "创建并启用")  # owner disabled while first is in flight

    def check(self, v, *, active, rev):
        ident = self.wire.posts[0]["id"]
        self.assertEqual(v.list.selection(), (ident,))
        self.assertEqual(v.detail.cget("text"), LABEL)
        self.assertEqual(v.list.item(ident, "values"),
                         ("启用" if active else "停用", "每周三 16:42", LABEL))
        self.assertIn("UTC · 固定偏移", v.plan.cget("text"))
        self.assertEqual(v.selected()["revision"], rev)
        self.assertEqual(v.buttons["stop"].instate(["!disabled"]), active)
        self.assertEqual(v.buttons["delete"].instate(["!disabled"]), not active)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT id,text,zone,minute,weekday,revision FROM assistant_recurring_rules"
                                        ).fetchall(), [(ident, LABEL, "UTC", "16:42", 2, rev)])

    def test_ordinary_create_separate_stop_start_delete_and_cold_reopen(self):
        def created(a,v):
            self.check(v,active=True,rev=1)
            self.assertEqual(v.text.get(),"")
            self.fix.click(v.window,"停用")
        def stopped(a,v):
            self.check(v,active=False,rev=2)
            with patch("tkinter.messagebox.askyesno", return_value=False) as decide:
                self.fix.click(v.window,"删除…")
            self.assertEqual(decide.call_args.kwargs["default"],"no")
            self.fix.click(v.window,"启用")
        def started(a,v): self.check(v,active=True,rev=3)
        self.run_ui([self.create,created,stopped,started])
        self.assertEqual([p["op"] for p in self.wire.posts], ["create","stop","start"])
        first = self.wire.reads[-1]
        def cold(a,v):
            self.assertNotEqual(first, v.epoch)
            self.assertEqual(v.list.selection(), ())
            self.assertEqual([p["op"] for p in self.wire.posts], ["create","stop","start"])
            v.list.selection_set(self.wire.posts[0]["id"])
            v.sync()
            self.check(v, active=False, rev=3)
            with patch("tkinter.messagebox.askyesno", return_value=True) as decide:
                self.fix.click(v.window,"删除…")
            self.assertEqual(decide.call_args.kwargs["default"], "no")
        def gone(a,v):
            self.assertEqual(v.list.get_children(), ())
            self.assertIn("不在列表",v.notice.cget("text"))
            self.assertEqual([p["op"] for p in self.wire.posts], ["create","stop","start","delete"])
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM assistant_recurring_rules").fetchone(), (0,))
        self.run_ui([cold,gone])

    def test_lost_receipt_reopen_confirms_exact_current_row_with_one_post_only(self):
        self.wire.fault = "drop"
        def lost(a,v):
            self.assertIn("未确认",v.notice.cget("text"))
            self.assertTrue(v.create_button.instate(["disabled"]))
            self.assertEqual(v.list.get_children(),())
            self.assertEqual(len(self.wire.posts),1)
            v.day.current(6)  # same text, different unsent schedule
            v.window.tk.call(v.window.protocol("WM_DELETE_WINDOW"))
            self.fix.click(a.panels["reminders"][0], "周期提醒…")
        def read(a,v):
            self.check(v,active=True,rev=1)
            self.assertEqual((v.text.get(),v.day.current()),(LABEL,6))
            self.assertIn("已核对当前规则", v.notice.cget("text"))
            self.assertEqual(len(self.wire.posts),1)
            self.assertEqual(len(self.wire.reads),2)
        self.run_ui([self.create,lost,read])

    def test_wrong_receipt_and_same_name_decoy_refuse_match_no_auto_retry(self):
        self.wire.fault = "wrong-id"
        def lost(a,v):
            self.assertIn("回执与所选规则不符",v.notice.cget("text"))
            original = self.wire.posts[0]
            # Genuine concurrent owner update + identically named active decoy.
            wire = self.wire.original
            wire(a.api,ROUTE,dict(op="stop",epoch=original["epoch"],id=original["id"],revision=1))
            wire(a.api,ROUTE,{**original,"id":"f"*32})
            self.fix.click(v.window,"刷新 / 核对")
        def unresolved(a,v):
            self.assertIn("无法确认结果",v.notice.cget("text"))
            self.assertEqual(len(v.list.get_children()),2)
            self.assertEqual(v.list.selection(),())
            self.assertTrue(v.create_button.instate(["disabled"]))
            self.assertEqual(len(self.wire.posts),1)
            with patch("tkinter.messagebox.askyesno",return_value=True):
                self.fix.click(v.window,"结束核对…")
        def acknowledged(a,v):
            self.assertFalse(v.pending)
            self.assertTrue(v.create_button.instate(["!disabled"]))
            self.assertEqual(len(self.wire.posts),1)
        self.run_ui([self.create,lost,unresolved,acknowledged])


    def test_pending_cannot_be_resolved_by_identical_active_rule_in_another_epoch(self):
        from test_proposal_http import local_app
        self.wire.fault = "drop"
        def swapped(a,v):
            payload = self.wire.posts[0]
            # Second genuine local service. Use identical ID/spec/revision/state on purpose.
            port = self.enterContext(local_app(self.db.with_name("other.sqlite")))
            target = AssistantAPI(port)
            epoch = self.wire.original(target, ROUTE)["epoch"]
            self.assertNotEqual(epoch, payload["epoch"])
            self.wire.original(target, ROUTE, {**payload, "epoch":epoch})
            self.wire.read_target = target
            self.fix.click(v.window, "刷新 / 核对")
        def changed(a,v):
            self.assertIn("不能用新服务确认", v.notice.cget("text"))
            self.assertEqual(v.list.get_children(), (self.wire.posts[0]["id"],))
            self.assertEqual(v.list.selection(), ())
            self.assertTrue(v.create_button.instate(["disabled"]))
            self.assertTrue(v.pending)
            self.assertEqual(len(self.wire.posts),1)
        self.run_ui([self.create,swapped,changed])
