"""Exact Word table evidence in the ordinary Tk conversation; fresh originals."""
from pathlib import Path
from contextlib import closing
import sqlite3
from threading import Event
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import (AssistantAPI, BASE, ChatAttachmentBatch, read_chat_attachments, thread_path,
                               submit_chat_attachments)
from uuid import uuid4
from test_attachment_typed_field import book, cols
import test_native_chat_attachments as fixture
from test_native_chat_attachments import RecordingAPI
from test_task_alerts import running_service
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
from windows_launcher import InstalledWindow

FIELD, VALUE = "封签编号", "Lot-73A"
WHERE = "正文第 2 张表，第 3 行（字段第 1 列 / 值第 2 列）"


@skipUnless(DOCX_AVAILABLE, "pinned real python-docx writer unavailable")
class NativeWordTableSource(TestCase):
    root = fixture.TestNativeChatAttachments.root
    pump = fixture.TestNativeChatAttachments.pump
    close = fixture.TestNativeChatAttachments.close

    def originals(self, home, *, value=VALUE):
        entries = (
            ("清单.txt", f"{FIELD}：{value}".encode()),
            ("清单.docx", stock_table((("字段", "值"), ("备注", "本项未引用")),
                (("Field", "Value"), ("备用编号", "不得泄露"), (FIELD, value)))),
            ("清单.xlsx", book(cols(6, FIELD, value))[1]),
        )
        result = []
        for name, raw in entries:
            p = home / name
            p.write_bytes(raw)
            result.append(p)
        return result

    def card(self, app):
        return app.attachment_card.get("1.0", "end-1c")

    def submit(self, control, owner, paths):
        items = read_chat_attachments(paths, (), field_tables=True)
        batch = ChatAttachmentBatch(owner, f"这三份附件的「{FIELD}」是什么？", uuid4().hex, items)
        return submit_chat_attachments(control, batch, [])[0]

    def show_result(self, root, app):
        if not app.attachment_history_open:
            app.attachment_history_button.invoke()
        app.attachment_read.invoke()
        self.pump(root, lambda: WHERE in self.card(app) and not app.active)

    def test_native_exact_word_table_preview(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder, "thread.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                api = RecordingAPI(port)
                control = AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名合成批次"})["id"]
                task = self.submit(control, owner, self.originals(Path(folder)))
                self.pump(root, lambda: control.task(task)["state"] == "complete")
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active
                          and app.attachment_history_rows == ((task, "complete"),))
                app.compose.insert("1.0", "需要保留的草稿")
                self.show_result(root, app)
                expected = self.card(app)
                self.assertIn(VALUE, expected)
                reads = [r for r in api.writes if "/sources/" in r[0]]
                self.assertEqual(reads, [], "result viewing must not fetch original sources")
                button = getattr(app, "attachment_table_read", None)
                self.assertTrue(button is not None and button.winfo_viewable(),
                                "ordinary conversation card has no Word table source action")
                root.focus_force()
                app.compose.focus_set()
                root.update()
                with patch("assistant_desktop.webbrowser.open", side_effect=AssertionError):
                    button.invoke()
                self.pump(root, lambda: "不是排版预览" in self.card(app) and not app.active)
                exact = self.card(app)
                for literal in (WHERE, f"字段：{FIELD}", f"值：{VALUE}", "附件 2", "清单.docx"):
                    self.assertIn(literal, exact)
                for forbidden in ("不得泄露", "本项未引用", "字段 A6"):
                    self.assertNotIn(forbidden, exact)
                self.assertEqual([r for r in api.writes if "/sources/" in r[0]], [
                    (f"/api/tasks/{task}/sources/1", {}, True)])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "需要保留的草稿")
                self.assertIs(root.focus_get(), app.compose)
                app.attachment_read.invoke()
                self.pump(root, lambda: self.card(app) == expected and not app.active)
                self.assertEqual(len(control.tasks()), 1)
                model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None

    def test_stale_source_receipt_does_not_follow_same_title_visit(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder, "thread.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                api, control = RecordingAPI(port), AssistantAPI(port)
                other, owner = [control.request(BASE + "/threads", {"title": "同名合成批次"})["id"]
                                for _ in range(2)]
                task = self.submit(control, owner, self.originals(Path(folder)))
                self.pump(root, lambda: control.task(task)["state"] == "complete")
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active
                          and app.attachment_history_rows == ((task, "complete"),))
                self.show_result(root, app)
                app.compose.insert("1.0", "甲会话的草稿")
                entered, release = Event(), Event()
                original = api.request
                def read(route, data=None, *, source_preview=False):
                    result = original(route, data, source_preview=source_preview)
                    if route == f"/api/tasks/{task}/sources/1" and not entered.is_set():
                        entered.set()
                        if not release.wait(10):
                            raise AssertionError("real checked source reply not released")
                    return result
                with patch.object(api, "request", new=read):
                    app.attachment_table_read.invoke()
                    try:
                        self.pump(root, entered.is_set)
                        pending = ("attachment-table", owner, task)
                        app.activate(other)
                        self.pump(root, lambda: app.chat_id == other and not (app.active-{pending}))
                        self.assertFalse(app.attachment_table_read.winfo_viewable())
                        self.assertNotIn(VALUE, self.card(app))
                        app.compose.insert("1.0", "乙会话的草稿")
                        app.activate(owner)
                        self.pump(root, lambda: app.chat_id == owner and not (app.active-{pending}))
                        app.attachment_history_button.invoke()
                        app.attachment_read.invoke()
                        self.pump(root, lambda: WHERE in self.card(app) and not (app.active-{pending}))
                        saved = self.card(app)
                    finally:
                        release.set()
                    self.pump(root, lambda: not app.active)
                self.assertEqual(saved, self.card(app))
                self.assertNotIn("不是排版预览", self.card(app))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "甲会话的草稿")
                app.activate(other)
                self.pump(root, lambda: not app.active)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "乙会话的草稿")
                self.assertEqual(control.request(thread_path(other) + "/task-links")["tasks"], [])
                self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/1", {}, True)])
                model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None

    def test_corrupt_original_retires_visible_proof_on_ordinary_refresh(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, patch("server.ask_model", side_effect=AssertionError) as model:
                db = Path(folder, "thread.sqlite")
                with running_service(db) as port:
                    control = AssistantAPI(port)
                    owner = control.request(BASE + "/threads", {"title": "同名合成批次"})["id"]
                    task = self.submit(control, owner, self.originals(Path(folder)))
                    self.pump(root, lambda: control.task(task)["state"] == "complete")
                # Open the existing task after a real service restart.
                with running_service(db) as port:
                    api, control = RecordingAPI(port), AssistantAPI(port)
                    app = InstalledWindow(root, api)
                    self.pump(root, lambda: app.chat_id == owner and not app.active)
                    self.show_result(root, app)
                    app.compose.insert("1.0", "刷新不能丢掉草稿")
                    app.attachment_table_read.invoke()
                    self.pump(root, lambda: "不是排版预览" in self.card(app) and not app.active)
                    with closing(sqlite3.connect(db)) as damaged:
                        damaged.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                        (f"{FIELD}：Lot-98Q".encode(), task, "清单.txt"))
                        damaged.commit()
                    self.assertEqual(control.task(task)["state"], "failed")
                    self.assertEqual(control.request(thread_path(owner) + "/task-links")["tasks"][0]["state"],
                                     "complete")  # metadata alone would miss this
                    app.refresh(explicit=True)
                    self.pump(root, lambda: not app.active and "未显示原文" in self.card(app))
                    self.assertNotIn(VALUE, self.card(app))
                    self.assertFalse(app.attachment_table_read.winfo_viewable())
                    self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/1", {}, True)])
                    self.assertEqual(app.compose.get("1.0", "end-1c"), "刷新不能丢掉草稿")
                    self.assertEqual(len(control.tasks()), 1)
                model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None

    def test_actual_response_wrong_physical_row_is_not_displayed(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder, "thread.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名合成批次"})["id"]
                task = self.submit(control, owner, self.originals(Path(folder)))
                self.pump(root, lambda: control.task(task)["state"] == "complete")
                app = InstalledWindow(root, api)
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.show_result(root, app)
                original = api.request
                def read(route, data=None, *, source_preview=False):
                    result = original(route, data, source_preview=source_preview)
                    if route == f"/api/tasks/{task}/sources/1":
                        self.assertEqual(result["word_table_locator"]["row"], 3)
                        result["word_table_locator"]["row"] = 2
                        result["text"] = result["text"].replace("第 3 行", "第 2 行")
                    return result
                with patch.object(api, "request", new=read):
                    app.attachment_table_read.invoke()
                    self.pump(root, lambda: not app.active and "未显示原文" in self.card(app))
                self.assertNotIn(VALUE, self.card(app))
                self.assertFalse(app.attachment_table_read.winfo_viewable())
                self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/1", {}, True)])
                model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None

    def test_two_same_filename_table_citations_use_exact_selected_slot_and_keyboard(self):
        root, app = self.root(), None
        try:
            with TemporaryDirectory() as folder, running_service(Path(folder, "thread.sqlite")) as port, \
                    patch("server.ask_model", side_effect=AssertionError) as model:
                home = Path(folder)
                second = home / "second"
                second.mkdir()
                first = self.originals(home)
                later = self.originals(second, value="KEEP-902")
                sources = (first[0], first[1], later[1])  # same basename, distinct bytes and ordinal
                api, control = RecordingAPI(port), AssistantAPI(port)
                owner = control.request(BASE + "/threads", {"title": "同名表格"})["id"]
                task = self.submit(control, owner, sources)
                self.pump(root, lambda: control.task(task)["state"] == "complete")
                app = InstalledWindow(root, api)
                root.geometry("700x500")
                self.pump(root, lambda: app.chat_id == owner and not app.active)
                self.show_result(root, app)
                self.assertIn("未选择其中任何一份作为答案", self.card(app))
                self.assertTrue(app.attachment_table_choice.winfo_viewable())
                self.assertEqual(tuple(app.attachment_table_choice["values"]),
                                 ("附件 2 · 第 2 表 / 第 3 行", "附件 3 · 第 2 表 / 第 3 行"))
                self.assertEqual(api.writes, [])
                app.attachment_table_choice.current(1)
                app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                self.assertEqual(api.writes, [], "selection is not source authorization")
                app.compose.insert("1.0", "保留同名任务的草稿")
                root.focus_force()
                app.attachment_card.focus_set()
                root.update()
                import sys
                physical = False
                if sys.platform == "linux":
                    from evidence.browser.measure_offline_first_turn_webkit import private_display
                    from evidence.desktop.check_native_long_proposal_layout import press
                    try:
                        private_display()
                        physical = True
                    except (RuntimeError, ValueError, OSError):
                        pass
                if physical:
                    print("authenticated private X11 keyboard evidence")
                    press(root, 0xff09)  # physical Tab from read-only card
                    self.assertIs(root.focus_get(), app.attachment_table_choice)
                    press(root, 0xff09)
                    self.assertIs(root.focus_get(), app.attachment_table_read)
                    press(root, ord(" "))
                else:
                    app.attachment_table_read.invoke()
                self.pump(root, lambda: not app.active and "不是排版预览" in self.card(app))
                self.assertIn("附件 3 · 清单.docx", self.card(app))
                self.assertIn("值：KEEP-902", self.card(app))
                self.assertNotIn(VALUE, self.card(app))
                self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)])
                if physical:
                    self.assertIs(root.focus_get(), app.attachment_table_read)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "保留同名任务的草稿")
                app.attachment_table_choice.current(0)
                app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
                root.update()
                self.assertNotIn("不是排版预览", self.card(app))
                self.assertEqual(len(api.writes), 1)
                app.attachment_table_read.invoke()
                self.pump(root, lambda: not app.active and "不是排版预览" in self.card(app))
                self.assertIn(f"值：{VALUE}", self.card(app))
                self.assertNotIn("KEEP-902", self.card(app))
                self.assertEqual(api.writes[-1], (f"/api/tasks/{task}/sources/1", {}, True))
                model.assert_not_called()
        finally:
            self.close(root, app)
            root = app = None
