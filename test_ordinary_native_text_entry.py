"""Actual Tk controls/private review with an inert owner double and a real offline chat."""
from dataclasses import dataclass
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from time import monotonic, sleep
import unittest
from uuid import uuid4

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from ordinary_native_text_entry import NativeTextEntry, _TITLE
from test_task_alerts import running_service

ASK = "请比较海棠和紫藤的花期。"


@dataclass(frozen=True)
class Offer:
    thread_id: str
    selection_epoch: int
    text: str
    model: str
    port: int
    operation: str


class Owner:
    def __init__(self):
        self.prepared = []
        self.approved = []
        self.writes = []
        self.live = None
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()

    def prepare(self, *args):
        self.live = Offer(*args, str(uuid4()))
        self.prepared.append(self.live)
        return self.live

    def approve(self, offer):
        if self.live is not offer:
            return False
        self.approved.append(offer)
        return True

    def run(self, offer):
        from types import SimpleNamespace
        self.entered.set()
        self.release.wait(3)
        if self.live is not offer:
            return SimpleNamespace(operation=offer.operation, state="not_authorized")
        self.writes.append(offer)
        return SimpleNamespace(operation=offer.operation, state="unknown")

    def invalidate(self):
        self.live = None

    def close(self):
        self.invalidate()


@unittest.skipUnless(os.environ.get("DISPLAY"), "isolated native Linux display required")
class NativeTextUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        enabled = gc.isenabled()
        gc.disable()
        if enabled:
            cls.addClassCleanup(gc.enable)
        cls.addClassCleanup(gc.collect)

    def wait(self, predicate):
        end = monotonic() + 4
        while monotonic() < end:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("private UI did not settle")

    def setUp(self):
        import tkinter as tk
        tmp = self.enterContext(TemporaryDirectory(prefix="private-text-ui-"))
        port = self.enterContext(running_service(Path(tmp) / "synthetic.sqlite"))
        api = AssistantAPI(port)
        self.thread, self.other = [api.request(BASE + "/threads", {"title": n})["id"] for n in ("A", "B")]
        self.root = tk.Tk()
        self.app = AssistantWindow(self.root, api)
        self.addCleanup(self.tear_ui)
        self.wait(lambda: self.app.snapshot.get("turn_resume_enabled") is True and not self.app.active)
        self.app.activate(self.thread)
        self.wait(lambda: not self.app.active)
        self.owner = Owner()
        self.entry = NativeTextEntry(self.app, self.owner)
        self.app.compose.insert("1.0", ASK)
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        self.failures = []
        self.root.report_callback_exception = lambda _t, exc, _tb: self.failures.append(exc)

    def tear_ui(self):
        self.owner.release.set()
        if not self.entry.closed:
            self.entry.close()
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        self.root.destroy()
        self.assertEqual(self.failures, [])

    def intact(self):
        self.assertEqual(self.owner.writes, [])
        self.assertEqual(self.app.api.request(thread_path(self.thread))["messages"], [])

    def click(self, name):
        def find(w):
            if w.winfo_class() == "TButton" and w.cget("text") == name:
                return w
            return next((b for c in w.winfo_children() if (b := find(c)) is not None), None)
        button = find(self.entry.dialog)
        self.assertIsNotNone(button, name)
        button.invoke()

    def open_review(self):
        e = self.entry
        e.button.invoke()
        self.assertIsNotNone(e.dialog)
        e.model_var.set("unit-synthetic")
        e.port_var.set("23451")
        self.click("核对本条发送…")
        self.assertEqual(e.offer.text, ASK)
        self.assertEqual(self.owner.writes, [])
        return e.offer

    def test_cancel_both_pages_empty_no_saved_message_no_send(self):
        for stage in ("before", "after"):
            if stage == "after":
                self.open_review()
            else:
                self.entry.button.invoke()
                self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("", ""))
            self.click("取消")
            self.assertIsNone(self.entry.dialog)
            self.assertEqual(self.app.compose.get("1.0", "end-1c"), ASK)
            self.assertEqual(self.owner.approved, [])
            self.intact()

    def test_edit_then_undo_change_target_thread_return_closes_stale_review(self):
        for action in ("edit-undo", "target", "switch-back", "destroy-dialog"):
            self.wait(lambda: self.entry.button.instate(["!disabled"]))
            self.open_review()
            if action == "edit-undo":
                self.app.compose.insert("end-1c", "Z")
                self.app.compose.delete("end-2c", "end-1c")
            elif action == "target":
                self.entry.port_var.set("23452")
            elif action == "destroy-dialog":
                self.entry.dialog.destroy()
            else:
                self.app.activate(self.other)
                self.app.activate(self.thread)
            self.wait(lambda: self.entry.dialog is None and not self.app.active)
            self.entry._confirm()  # retired callback is inert
            self.assertEqual(self.owner.approved, [])
            self.intact()

    def test_unknown_reads_exact_id_no_second_write_or_other_thread_status(self):
        offer = self.open_review()
        self.click("仅发送这一条")
        self.wait(lambda: self.entry.button.cget("text") == "核对本条状态" and not self.app.active)
        self.assertEqual(self.owner.writes, [offer])
        self.assertEqual(self.owner.approved, [offer])
        paths = []
        original = self.app.api.request
        def record(path, data=None, **kw):
            paths.append((path, data))
            return original(path, data, **kw)
        self.app.api.request = record
        self.entry.button.invoke()
        self.wait(lambda: not self.app.active)
        self.assertEqual(paths, [(thread_path(self.thread) + "/turns/" + offer.operation, None)])
        self.assertEqual(self.owner.writes, [offer])
        self.app.activate(self.other)
        self.wait(lambda: not self.app.active)
        self.assertEqual(self.entry.button.cget("text"), _TITLE)
        self.assertNotIn(ASK, self.app.history.get("1.0", "end-1c"))
        self.app.compose.insert("1.0", "another draft")
        self.wait(lambda: self.entry.button.instate(["!disabled"]))
        self.entry.button.invoke()
        self.assertEqual((self.entry.model_var.get(), self.entry.port_var.get()), ("unit-synthetic", "23451"))
        self.click("取消")
        self.assertEqual(self.owner.writes, [offer])

    def test_edit_after_approval_before_worker_sends_revokes_without_wire(self):
        self.owner.release.clear()
        offer = self.open_review()
        self.click("仅发送这一条")
        self.wait(self.owner.entered.is_set)
        self.app.compose.insert("end-1c", "修改")
        self.owner.release.set()
        self.wait(lambda: not self.app.active)
        self.assertEqual(self.owner.approved, [offer])
        self.intact()
        self.assertIn("修改", self.app.compose.get("1.0", "end-1c"))

    def test_window_retirement_prevents_pending_authorized_write(self):
        self.owner.release.clear()
        self.open_review()
        self.click("仅发送这一条")
        self.wait(self.owner.entered.is_set)
        self.entry.close()
        self.owner.release.set()
        self.wait(lambda: not self.app.active)
        self.intact()

    def test_tab_change_while_reviewing_revokes_the_offer(self):
        self.open_review()
        self.app.tabs.select(1)
        self.wait(lambda: self.entry.dialog is None)
        self.assertIsNone(self.owner.live)
        self.intact()

    def test_model_and_normal_send_actions_visible_at_minimum_desktop_size(self):
        from tkinter import font as tkfont
        self.root.geometry("700x500")
        default = tkfont.nametofont("TkDefaultFont", root=self.root)
        original = default.cget("size")
        original_scale = float(self.root.tk.call("tk", "scaling"))
        try:
            for scale in (original_scale, 120 / 72, 2.0):
                self.root.tk.call("tk", "scaling", scale)
                for size in (original, 15):
                    with self.subTest(scale=scale, size=size):
                        default.configure(size=size)
                        self.root.update()
                        for button in (self.entry.button, self.app.send_button, self.app.chat_only_button):
                            label = button.cget("text")
                            self.assertTrue(button.winfo_viewable(), label)
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth() - 1, label)
                            self.assertGreaterEqual(button.winfo_width(), default.measure(label) + 4, label)
        finally:
            self.root.tk.call("tk", "scaling", original_scale)
            default.configure(size=original)

    def test_plain_only_no_inherited_attachment_or_proposal(self):
        self.app.attachment_pending[self.thread] = object()
        self.entry.open()
        self.assertIsNone(self.entry.dialog)
        del self.app.attachment_pending[self.thread]
        self.app.compose.delete("1.0", "end")
        self.app.compose.insert("1.0", "明天上午九点提醒我喝水")
        self.entry.open()
        self.assertIsNone(self.entry.dialog)
        self.assertIn("提醒或跟进", self.app.status.get())
        self.intact()
