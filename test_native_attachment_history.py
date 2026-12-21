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
