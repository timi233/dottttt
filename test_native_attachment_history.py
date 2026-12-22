"""Read-only, exact-thread native attachment history and result presentation."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from assistant_desktop import (AssistantAPI, AssistantWindow, BASE, ChatAttachment,
                               ChatAttachmentBatch, ClientError, attachment_history_rows,
                               read_attachment_card, submit_chat_attachments, thread_path)
from test_task_alerts import running_service


class AttachmentHistory(TestCase):
    def test_registration_only_bounded_unique_task_ids(self):
        task = "0" * 32
        row = {"task_id": task, "state": "complete", "inline": True}
        self.assertEqual(attachment_history_rows({"tasks": [dict(row, inline=False),]}), ())
        self.assertEqual(attachment_history_rows({"tasks": [row]}), ((task, "complete"),))
        for bad in [None, {}, {"tasks": [row] * 21}, {"tasks": [row, row]}, {"tasks": [dict(row, state=[]) ]}]:
            with self.subTest(bad=str(bad)[:50]), self.assertRaises(ClientError):
                attachment_history_rows(bad)

    def test_exact_manifest_order_and_task_binding(self):
        task, owner = "1" * 32, "2" * 32
        files = [{"filename": "同名.txt", "sha256": i * 64} for i in "ab"]
        doc = {"batch_id": task, "state": "complete", "ready": 2, "expected": 2,
               "files": [dict(f, status="ready") for f in files],
               "result": {"files": files, "mode": "literal-fields", "text": "可靠原文字段"}}
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete", "inline": True}]}
        api.task.return_value = doc
        self.assertIn("附件 2 · 同名.txt · bbbbbbbbbbbb", read_attachment_card(api, owner, task))
        api.request.assert_called_once_with(thread_path(owner) + "/task-links")
        changed = deepcopy(doc)
        changed["result"]["files"].reverse()
        for bad in [changed, dict(doc, batch_id=owner), dict(doc, ready=True), dict(doc, source="other"),
                    dict(doc, result=dict(doc["result"], text="untrusted\u202ereversed"))]:
            api.task.return_value = bad
            with self.assertRaises(ClientError):
                read_attachment_card(api, owner, task)
        api.task.reset_mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete"}]}
        with self.assertRaises(ClientError):
            read_attachment_card(api, owner, task)
        api.task.assert_not_called()

    def test_withheld_status_appears_before_all_three_sources_without_fetching_originals(self):
        from openqa_publication import withhold_attachment_draft
        task, owner = "5"*32, "6"*32
        files = [{"filename": "同名.txt", "sha256": c*64} for c in "abc"]
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state":"complete","inline":True}]}
        api.task.return_value = {"batch_id": task, "state":"complete", "ready":3, "expected":3,
                                 "files":[dict(f,status="ready") for f in files],
                                 "result":withhold_attachment_draft(files)}
        card = read_attachment_card(api, owner, task)
        self.assertTrue(card.startswith("未给出结论 · 3 份附件\n这次没有给出结论"))
        sources = card.split("原件清单（3 份）\n",1)[1].splitlines()
        self.assertEqual(sources, [f"附件 {i} · 同名.txt · {c*12}" for i,c in enumerate("abc",1)])
        api.request.assert_called_once_with(thread_path(owner) + "/task-links")
        api.task.assert_called_once_with(task)

    def test_card_normalizes_only_crlf_not_controls_and_keeps_receipt_exact(self):
        task, owner = "3"*32, "4"*32
        files = [{"filename": "同名.txt", "sha256": c*64} for c in "abc"]
        api = Mock()
        api.request.return_value = {"tasks": [{"task_id": task, "state": "complete", "inline": True}]}
        text = "甲\r\n\r\n乙\n丙\r\n"
        doc = {"batch_id": task, "state":"complete", "ready":3, "expected":3,
               "files":[dict(f,status="ready") for f in files],
               "result":{"files": files, "mode":"offline", "text":text}}
        api.task.return_value = doc
        before = deepcopy(doc)
        self.assertIn("离线核对 · 3 份附件\n甲\n\n乙\n丙\n\n\n原件清单（3 份）",
                      read_attachment_card(api, owner, task))
        self.assertEqual(doc, before)
        for bad in ("\r", "\r\r\n", "\x00", "\x1b", "\u202e", "\u2028", "\u2029", "\x85", "\b"):
            doc["result"]["text"] = "开头\r\n正文" + bad + "结尾"
            with self.subTest(control=repr(bad)), self.assertRaises(ClientError):
                read_attachment_card(api, owner, task)
        doc["result"]["text"] = "a" + "\r\n"*32000
        with self.assertRaises(ClientError):
            read_attachment_card(api, owner, task)

    def test_two_batches_exact_same_title_right_result_and_stale_read_cannot_paint(self):
        import tkinter as tk
        from uuid import uuid4
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        try:
            with TemporaryDirectory() as td, running_service(Path(td, "test.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                api = AssistantAPI(port)
                other, owner = [api.request(BASE + "/threads", {"title":"同名对话"})["id"] for _ in range(2)]

                def seed(thread, label):
                    items = []
                    for i in (1, 2):
                        raw = f"负责人：{label}{i}".encode()
                        items.append(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest()))
                    batch = ChatAttachmentBatch(thread, "每份附件的负责人是谁？", uuid4().hex, tuple(items))
                    return submit_chat_attachments(api, batch, [])[0]
                old, new, foreign = seed(owner, "甲"), seed(owner, "乙"), seed(other, "丙")
                def wait(test):
                    stop = monotonic() + 8
                    while monotonic() < stop:
                        root.update()
                        if test():
                            return
                        sleep(.015)
                    self.fail("native history state did not settle")
                wait(lambda: all(api.task(t).get("state") == "complete" for t in [old,new,foreign]))
                app = AssistantWindow(root, api)
                wait(lambda: app.chat_id == owner and len(app.attachment_history_rows) == 2)
                self.assertEqual(app.attachment_history_rows, ((new, "complete"), (old, "complete")))
                app.compose.insert("1.0", "不应丢失的草稿")
                app.compose.focus_force()
                root.update()
                app.attachment_history_button.invoke()
                self.assertTrue(app.attachment_history_open)
                app.attachment_choice.current(1)
                app.attachment_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                def card():
                    return app.attachment_card.get("1.0","end-1c")
                app.attachment_read.invoke()
                wait(lambda: "甲1" in card())
                self.assertTrue(card().startswith("原文核对 · 2 份附件\n"))
                self.assertLess(card().index("甲1"), card().index("原件清单（2 份）"))
                self.assertNotIn("乙1", card())
                self.assertLess(card().index("甲1"), card().index("甲2"))
                self.assertIs(root.focus_get(), app.compose)
                self.assertEqual(app.compose.get("1.0","end-1c"), "不应丢失的草稿")

                begin, release = Event(), Event()
                true_task = api.task
                def delayed(task):
                    begin.set()
                    if not release.wait(6):
                        raise AssertionError("timed out awaiting switch")
                    return true_task(task)
                with patch.object(api, "task", side_effect=delayed):
                    app.attachment_choice.current(0)
                    app.attachment_choice.event_generate("<<ComboboxSelected>>")
                    root.update()
                    app.attachment_read.invoke()
                    try:
                        wait(begin.is_set)
                        app.activate(other)
                        wait(lambda: app.attachment_history_rows == ((foreign, "complete"),))
                    finally:
                        release.set()
                    wait(lambda: not app.active)
                self.assertNotIn("乙1", card())
                self.assertFalse(app.attachment_history_open)
                app.attachment_history_button.invoke()
                app.attachment_read.invoke()
                wait(lambda: "丙1" in card())
                app.activate(owner)
                wait(lambda: len(app.attachment_history_rows) == 2)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "不应丢失的草稿")
                self.assertEqual(len(api.tasks()), 3)
                model.assert_not_called()
        finally:
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()

class AttachmentHistoryControls(TestCase):
    """Exercise the actual tray at the widths available on a dragged split pane."""

    def setUp(self):
        import tkinter as tk
        from tkinter import ttk
        try:
            root = self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display required")
        self.addCleanup(root.destroy)
        self.app = a = AssistantWindow.__new__(AssistantWindow)
        a.tk, a.ttk, a.root = tk, ttk, root
        a.chat_id, a.active = "2" * 32, set()
        a.snapshot, a.api = {"inline_attachments_enabled": True}, Mock()
        a.load_chat_attachment_resumes = Mock()
        root.geometry("480x400")
        a._init_chat_attachments(root)
        a.compose = tk.Text(root, height=2, width=1)
        a.compose.bind("<Shift-Tab>", lambda event: a.traverse_composer(event, reverse=True))
        if root.tk.call("tk", "windowingsystem") == "x11":
            a.compose.bind("<ISO_Left_Tab>", lambda event: a.traverse_composer(event, reverse=True))
        a.compose.pack(fill="x")
        a.compose.insert("1.0", "保留的草稿")
        root.update()
        a.compose.focus_force()
        root.update()

    def test_empty_loading_and_failure_are_distinct_and_never_read_a_result(self):
        a = self.app
        reads = []
        a.run = lambda key, work, done, **kw: reads.append((done, kw["on_error"]))
        a.load_chat_attachment_links(a.chat_id)
        done, failed = reads.pop()
        a.attachment_history_button.invoke()
        self.root.update()
        card = lambda: a.attachment_card.get("1.0", "end-1c")
        self.assertIn("正在读取", card())
        self.assertNotIn("0 批", a.attachment_history_button["text"])
        failed("synthetic error")
        self.assertIn("未能读取", card())
        self.assertNotIn("0 批", a.attachment_history_button["text"])
        a.load_chat_attachment_links(a.chat_id)
        reads.pop()[0](())
        self.assertIn("没有查到", card())
        self.assertIn("0 批", a.attachment_history_button["text"])
        self.assertFalse(a.attachment_picker_bar.winfo_manager())
        for state, marker in (("collecting","没有收齐"), ("queued","已排队"), ("running","正在处理"),
                              ("failed","未处理完成")):
            a._paint_attachment_history((("a"*32, state),))
            self.assertIn(marker, card())
            self.assertTrue(a.attachment_read.instate(["disabled"]))
            a.attachment_read.invoke()
        self.assertTrue(a.attachment_history_open)
        self.assertIs(self.root.focus_get(), a.compose)
        self.assertEqual(a.compose.get("1.0", "end-1c"), "保留的草稿")
        a.snapshot = {}
        a.load_chat_attachment_links(a.chat_id)
        self.assertFalse(a.attachment_history_button.winfo_manager())
        self.assertFalse(a.attachment_history_open)
        self.assertFalse(reads)
        self.assertEqual(a.api.mock_calls, [])

    def test_readable_order_exact_identity_narrow_layout_and_keyboard_exit(self):
        a, root = self.app, self.root
        recent, earlier = ("a"*31 + suffix for suffix in "12")
        rows = ((recent,"complete"), (earlier,"complete"))
        a._paint_attachment_history(rows)
        a.attachment_history_button.invoke()
        root.update()
        self.assertEqual(tuple(a.attachment_choice["values"]), ("最新一批 · 已有结果", "从新到旧第 2 批 · 已有结果"))
        a.attachment_choice.current(1)
        a.attachment_choice.event_generate("<<ComboboxSelected>>")
        root.update()
        a._paint_attachment_history((("b"*32,"queued"),) + rows)
        self.assertEqual(a.attachment_history_rows[a.attachment_choice.current()][0], earlier)
        self.assertEqual(a.attachment_choice.get(), "从新到旧第 3 批 · 已有结果")
        for width, stacked in ((480, False), (160, True), (480, False)):
            root.geometry(f"{width}x400")
            root.update()
            bar, choose, button = a.attachment_picker_bar, a.attachment_choice, a.attachment_read
            self.assertEqual(bar.winfo_width(), width)
            for widget in (choose, button):
                self.assertTrue(widget.winfo_viewable())
                self.assertLessEqual(widget.winfo_x() + widget.winfo_width(), width)
            if stacked:
                self.assertGreaterEqual(button.winfo_y(), choose.winfo_y() + choose.winfo_height())
            else:
                self.assertGreaterEqual(button.winfo_x(), choose.winfo_x() + choose.winfo_width())
        self.assertIs(root.focus_get(), a.compose)
        a.attachment_read.focus_set()
        root.update()
        a.attachment_read.event_generate("<Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_card)
        a.attachment_card.event_generate("<Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.compose)
        a.compose.event_generate("<Shift-Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_card)
        a.attachment_card.event_generate("<Shift-Tab>")
        root.update()
        self.assertIs(root.focus_get(), a.attachment_read)
        self.assertEqual(a.compose.get("1.0","end-1c"), "保留的草稿")
        self.assertEqual(a.api.mock_calls, [])
