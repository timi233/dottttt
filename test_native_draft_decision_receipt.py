"""Native draft approval receipt fencing, on actual private Tk/HTTP/SQLite."""
from contextlib import ExitStack, closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import assistant_desktop as native
from test_task_alerts import running_service

BASE, DRAFTS = native.BASE, native.BASE + "/drafts"


class HeldAPI(native.AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.snapshot_held, self.release_snapshot = Event(), Event()
        self.decision_held, self.release_decision = Event(), Event()
        self.hold_snapshot = self.hold_decision = False
        self.decision_fault = self.read_fault = None
        self.posts, self.reads = [], []

    def request(self, path, data=None, *, source_preview=False):
        decision = path == DRAFTS and data is not None and "approve" in data
        if decision:
            self.posts.append(data.copy())
        if path.startswith(DRAFTS + "/") and data is None:
            self.reads.append(path)
        if decision and self.decision_fault == "before":
            raise native.ClientError("合成：请求尚未送达")
        result = super().request(path, data, source_preview=source_preview)
        if path.startswith(DRAFTS + "/") and data is None and self.read_fault == "wrong":
            return {**result, "created_at": "2001-01-01T00:00:00.000000+00:00"}
        if path == BASE and data is None and self.hold_snapshot:
            self.hold_snapshot = False
            self.snapshot_held.set()
            if not self.release_snapshot.wait(8):
                raise AssertionError("held pre-decision snapshot not released")
        if decision:
            if self.hold_decision:
                self.decision_held.set()
                if not self.release_decision.wait(8):
                    raise AssertionError("held durable decision not released")
            if self.decision_fault == "lost":
                raise native.ClientError("合成：已保存但回执丢失")
            if self.decision_fault == "wrong":
                return {**result, "id": "f"*32, "text": "WRONG-CONTENT"}
        return result


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk modal required")
class NativeDraftDecisionReceipt(TestCase):
    def setUp(self):
        import tkinter as tk
        resources = self.enterContext(ExitStack())
        self._workers = []
        self.app = None
        self.root = tk.Tk()
        self.addCleanup(self.close)
        resources.enter_context(patch.object(native, "threading", SimpleNamespace(Thread=self.thread)))
        self.db = Path(resources.enter_context(TemporaryDirectory())) / "drafts.sqlite"
        self.model = resources.enter_context(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.port = resources.enter_context(running_service(self.db))
        self.control, self.api = native.AssistantAPI(self.port), HeldAPI(self.port)
        self.old, self.other = [self.control.request(BASE + "/threads", {"title": "相同会话名"})["id"]
                                for _ in range(2)]
        self.sibling, self.target = [self.control.request(DRAFTS, {"text": "同名草稿正文"}) for _ in range(2)]
        self.app = native.AssistantWindow(self.root, self.api)
        self.pump(lambda: self.app.chat_id == self.other and not self.app.active)
        self.panel()
        self.assertEqual(self.app.selected_record("drafts"), self.target)

    def thread(self, *args, **kwargs):
        worker = Thread(*args, **kwargs)
        self._workers.append(worker)
        return worker

    def close(self):
        if self.app is not None:
            self.api.release_decision.set()
            self.api.release_snapshot.set()
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        for worker in self._workers:
            worker.join(10)
            self.assertFalse(worker.is_alive())
        if self.app is not None:
            self.app._detach_memory_search()
        self.root.destroy()
        self.root = self.app = None
        gc.collect()

    def pump(self, condition):
        until = monotonic() + 8
        while monotonic() < until:
            self.root.update()
            if condition():
                return
            sleep(.01)
        self.fail(self.app.status.get())

    def panel(self):
        self.app.tabs.select(self.app.panels["drafts"][0])
        self.root.update()

    def click_yes(self, approve=True):
        pressed = []
        closed = False
        button = self.app._draft_decision_buttons[0 if approve else 1]

        def finish():
            if closed:
                return
            msg = ".__tk__messagebox"
            if not int(self.root.tk.call("winfo", "exists", msg)):
                self.root.after(10, finish)
                return
            pressed.append(self.root.tk.call("wm", "title", msg))
            self.root.tk.call(msg + ".yes", "invoke")

        timeout = self.root.after(2500, lambda: self.root.tk.call("destroy", ".__tk__messagebox"))
        try:
            self.root.after(5, finish)
            button.invoke()
        finally:
            closed = True
            self.root.after_cancel(timeout)
        self.assertEqual(pressed, ["确认操作"])

    def states(self):
        with closing(sqlite3.connect(self.db)) as db:
            return dict(db.execute("SELECT id,state FROM assistant_drafts"))

    def test_held_old_snapshot_cannot_reopen_approved_draft(self):
        self.api.hold_snapshot = True
        self.app.refresh()
        self.pump(self.api.snapshot_held.is_set)
        self.click_yes()
        self.pump(lambda: "change-drafts" not in self.app.active)
        self.assertEqual(self.states(), {self.target["id"]: "approved", self.sibling["id"]: "pending"})
        self.assertEqual(self.app.selected_record("drafts")["state"], "approved",
                         "committed decision should render without waiting for an obsolete list")
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._draft_decision_buttons))
        self.api.release_snapshot.set()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.app.selected_record("drafts")["state"], "approved")
        self.assertEqual(self.api.posts, [{"id":self.target["id"], "approve":True}])
        self.model.assert_not_called()

    def test_lost_rejection_only_read_original_then_restore_terminal_state(self):
        self.api.decision_fault = "lost"
        self.click_yes(False)
        self.pump(lambda: "change-drafts" not in self.app.active)
        self.assertEqual(self.states(), {self.target["id"]: "rejected", self.sibling["id"]: "pending"})
        confirm, reject = self.app._draft_decision_buttons
        self.assertIn("核对", confirm.cget("text"))
        self.assertTrue(reject.instate(["disabled"]))
        self.assertIn("待核对", self.app.panels["drafts"][3].get("1.0","end-1c"))
        reject.invoke()
        self.assertEqual(len(self.api.posts), 1)
        self.root.focus_force()
        confirm.focus_set()
        self.root.update()
        confirm.invoke()
        self.pump(lambda: not self.app.active and self.app.selected_record("drafts")["state"] == "rejected")
        self.assertEqual(self.api.reads, [DRAFTS + "/" + self.target["id"]])
        self.assertEqual(len(self.api.posts), 1)
        self.assertIs(self.root.focus_get(), confirm)
        self.model.assert_not_called()

    def test_unknown_pre_dispatch_then_exact_pending_read_requires_fresh_confirmation(self):
        self.api.decision_fault = "before"
        self.click_yes()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.states(), {self.target["id"]: "pending", self.sibling["id"]: "pending"})
        confirm, reject = self.app._draft_decision_buttons
        self.api.read_fault = "wrong"
        confirm.invoke()
        self.pump(lambda: not self.app.active)
        self.assertIn("核对", confirm.cget("text"))
        self.assertTrue(reject.instate(["disabled"]))
        self.api.read_fault = self.api.decision_fault = None
        confirm.invoke()
        self.pump(lambda: not self.app.active)
        self.assertEqual(confirm.cget("text"), "批准所选")
        self.assertTrue(reject.instate(["!disabled"]))
        self.assertEqual(self.api.posts, [{"id": self.target["id"], "approve": True}])
        self.assertEqual(self.api.reads, [DRAFTS + "/" + self.target["id"]] * 2)
        self.click_yes()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.states(), {self.target["id"]: "approved", self.sibling["id"]: "pending"})
        self.assertEqual(self.api.posts, [{"id": self.target["id"], "approve": True}] * 2)
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._draft_decision_buttons))
        self.model.assert_not_called()

    def test_malformed_late_reply_does_not_overwrite_current_conversation_or_sibling(self):
        self.api.hold_decision = True
        self.api.decision_fault = "wrong"
        self.click_yes()
        self.pump(self.api.decision_held.is_set)
        self.app.tabs.select(self.app.chat_tab)
        self.app.compose.insert("1.0", "甲会话未提交草稿")
        self.app.activate(self.old)
        self.pump(lambda: self.app.chat_id == self.old and not (self.app.active - {"change-drafts"}))
        self.app.compose.insert("1.0", "乙会话未提交草稿")
        self.root.focus_force()
        self.app.compose.focus_set()
        self.root.update()
        self.api.release_decision.set()
        self.pump(lambda: not self.app.active)
        self.assertIs(self.root.focus_get(), self.app.compose)
        self.assertEqual(self.app.tabs.select(), str(self.app.chat_tab))
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "乙会话未提交草稿")
        self.app.activate(self.other)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "甲会话未提交草稿")
        self.panel()
        self.assertIn("核对", self.app._draft_decision_buttons[0].cget("text"))
        self.assertNotIn("WRONG-CONTENT", self.app.panels["drafts"][3].get("1.0","end-1c"))
        self.assertEqual(self.states(), {self.target["id"]: "approved", self.sibling["id"]: "pending"})
        self.app._draft_decision_buttons[0].invoke()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.api.reads, [DRAFTS + "/" + self.target["id"]])
        self.assertEqual(self.api.posts, [{"id":self.target["id"], "approve":True}])
        self.model.assert_not_called()
