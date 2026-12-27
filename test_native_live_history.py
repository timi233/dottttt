"""Ordinary native desktop live history: exact, read-only, append-only sync."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from desktop import ClientError
from test_task_alerts import running_service


@unittest.skipUnless(os.getenv("DISPLAY") or sys.platform in ("win32", "darwin"), "native display required")
class NativeLiveHistory(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        gc.collect()
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        self.addCleanup(self.verify_lifetime)
        self.addCleanup(gc.collect)
        self.witnesses = {}
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.port = self.enterContext(running_service(folder / "native.sqlite"))
        self.control, self.api = (AssistantAPI(self.port) for _ in range(2))
        self.a, self.b = [self.control.request(BASE + "/threads", {"title": "同名"})["id"] for _ in range(2)]
        self.path, self.sibling = thread_path(self.a), thread_path(self.b)
        self.paths, self.writes = [], []
        self.intercept = None
        self.release = Event()
        real = self.api.request
        def wire(path, data=None, **kwargs):
            if data is not None:
                self.writes.append(path)
            if path in (self.path, self.sibling, self.path + "/history-head", self.sibling + "/history-head"):
                self.paths.append(path)
            doc = real(path, data, **kwargs)
            return self.intercept(path, doc) if self.intercept else doc
        self.api.request = wire
        self.api.chat_post = lambda path, data: self.fail("automatic sync must not send")
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native display required")
        self.addCleanup(self.destroy)
        self.app = AssistantWindow(self.root, self.api)
        self.witnesses.update(root=ref(self.root), app=ref(self.app))
        self.witnesses.update({name: ref(value) for name, value in vars(self.app).items()
                               if isinstance(value, tk.Variable)})
        self.settle(lambda: self.app.snapshot and not self.app.active)
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.root.update()
        self.paths.clear()

    def settle(self, predicate, seconds=5):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("native history check did not settle")

    def destroy(self):
        self.release.set()
        try:
            self.settle(lambda: not self.app.active)
        finally:
            for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(timer)
            self.root.destroy()
            self.app = self.root = None

    def verify_lifetime(self):
        self.assertEqual([name for name, witness in self.witnesses.items() if witness() is not None], [])

    def tick(self):
        # Invoke the same callback scheduled every 7 seconds without sleeping
        # through several periods; do not call an implementation-specific sync.
        self.app.tick()
        self.settle(lambda: not self.app.active)
        self.root.update()

    def test_unchanged_head_then_external_update_to_empty_visible_thread(self):
        self.tick()
        before = self.app.history.get("1.0", "end")
        self.assertEqual(self.paths, [self.path + "/history-head"])
        self.assertEqual(self.app.history.get("1.0", "end"), before)

        self.app.compose.insert("1.0", " 未发草稿\n ")
        self.app.compose.focus_force()
        self.root.update()
        self.control.chat(self.a, "另一端的新消息")
        self.control.chat(self.b, "不应读取的另一会话")
        self.paths.clear()
        self.tick()
        self.assertIn("另一端的新消息", self.app.history.get("1.0", "end"))
        self.assertNotIn("不应读取的另一会话", self.app.history.get("1.0", "end"))
        self.assertEqual(self.paths, [self.path + "/history-head", self.path, self.path + "/history-head"])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), " 未发草稿\n ")
        self.assertIs(self.root.focus_get(), self.app.compose)
        self.assertEqual(self.writes, [])
        self.paths.clear()
        self.tick()
        self.assertEqual(self.paths, [self.path + "/history-head"])

    def test_external_append_preserves_reading_position_selection_and_notice(self):
        self.control.chat(self.a, "\n".join(f"第 {i} 行阅读测试" for i in range(100)))
        self.app.refresh(True)
        self.settle(lambda: not self.app.active)
        h = self.app.history
        h.focus_force()
        h.yview("35.0")
        h.tag_add("sel", "36.0", "36.end")
        self.root.update()
        self.assertLess(h.yview()[1], .9)
        before = (h.index("@3,3"), h.tag_ranges("sel"), h.get("36.0", "36.end"))
        self.app.status.set("上一次保存回执")
        self.control.chat(self.a, "另端附加的记录")
        self.paths.clear()
        self.tick()
        self.assertIn("另端附加的记录", h.get("1.0", "end"))
        self.assertEqual((h.index("@3,3"), h.tag_ranges("sel"), h.get("36.0", "36.end")), before)
        self.assertIs(self.root.focus_get(), h)
        self.assertEqual(self.app.status.get(), "上一次保存回执")
        self.assertTrue(self.app._latest_button.winfo_viewable())
        self.assertEqual(self.paths, [self.path + "/history-head", self.path, self.path + "/history-head"])
        self.assertEqual(self.writes, [])

    def test_head_late_after_navigation_never_reads_deselected_history(self):
        held = Event()
        self.control.chat(self.a, "迟到的 A")
        def hold(path, doc):
            if path == self.path + "/history-head":
                held.set()
                if not self.release.wait(5):
                    raise AssertionError("未释放合成回执")
            return doc
        self.intercept = hold
        self.app.tick()
        self.settle(held.is_set)
        self.app.activate(self.b)
        self.settle(lambda: self.app._intro_owner == (self.b,))
        self.release.set()
        self.settle(lambda: not self.app.active)
        self.assertNotIn("迟到的 A", self.app.history.get("1.0", "end"))
        self.assertEqual(self.paths, [self.path + "/history-head", self.sibling])
        self.assertEqual(self.writes, [])

    def test_mismatched_epoch_or_nonprefix_receipt_not_rendered(self):
        self.control.chat(self.a, "先前的文字")
        self.app.refresh(True)
        self.settle(lambda: not self.app.active)
        before = self.app.history.get("1.0", "end")
        self.control.chat(self.a, "只有符合证据才显示")
        for fault in ("epoch", "prefix", "second-epoch"):
            with self.subTest(fault=fault):
                self.paths.clear()
                count = [0]
                def corrupt(path, doc):
                    if path == self.path + "/history-head":
                        count[0] += 1
                        if fault == "epoch" or (fault == "second-epoch" and count[0] == 2):
                            return dict(doc, epoch="f" * 32)
                    if fault == "prefix" and path == self.path:
                        return {"messages": [dict(row, text="错误旧段落") if i == 0 else row
                                             for i, row in enumerate(doc["messages"])]}
                    return doc
                self.intercept = corrupt
                self.tick()
                self.assertEqual(self.app.history.get("1.0", "end"), before)
                self.assertEqual(self.paths, ([self.path + "/history-head"] if fault == "epoch" else
                                             [self.path + "/history-head", self.path] if fault == "prefix" else
                                             [self.path + "/history-head", self.path, self.path + "/history-head"]))
        self.intercept = None
        self.tick()
        self.assertIn("只有符合证据才显示", self.app.history.get("1.0", "end"))
        self.assertEqual(self.writes, [])

    def test_real_seven_second_timer_receives_without_user_input(self):
        self.control.chat(self.a, "按正常轮询收到的消息")
        self.app.compose.insert("1.0", "仍在写")
        self.settle(lambda: "按正常轮询收到的消息" in self.app.history.get("1.0", "end")
                    and not self.app.active, seconds=9)
        self.assertEqual(self.paths, [self.path + "/history-head", self.path, self.path + "/history-head"])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "仍在写")
        self.assertEqual(self.writes, [])

    def test_uncertain_saved_turn_is_not_resolved_by_passive_history(self):
        turns = self.path + "/turns"
        sent = []
        raw = "回执尚未核对的原话"
        def lost(path, payload):
            sent.append((path, payload))
            self.control.chat_post(path, payload)
            raise ClientError("合成测试：保存后丢失回执")
        def unavailable(path, doc):
            if path.startswith(turns + "/"):
                raise ClientError("合成测试：准确核对暂不可用")
            return doc
        self.api.chat_post = lost
        self.intercept = unavailable
        self.app.compose.insert("1.0", raw)
        self.app.chat_only_button.invoke()
        self.settle(lambda: self.a in self.app.unacknowledged_turns and not self.app.active)
        operation = self.app.unacknowledged_turns[self.a]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], turns)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), raw)
        self.assertNotIn(raw, self.app.history.get("1.0", "end"))
        self.paths.clear()
        self.tick()
        self.assertEqual(self.paths, [])
        self.assertIs(self.app.unacknowledged_turns[self.a], operation)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), raw)
        self.assertEqual(len(sent), 1)
        self.intercept = None
        self.app.turn_receipt_button.invoke()
        self.settle(lambda: self.a not in self.app.unacknowledged_turns and not self.app.active)
        self.assertIn(raw, self.app.history.get("1.0", "end"))
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "")
        self.assertEqual(len(sent), 1)
        self.assertEqual([m["text"] for m in self.control.request(self.path)["messages"] if m["role"] == "user"],
                         [raw])
