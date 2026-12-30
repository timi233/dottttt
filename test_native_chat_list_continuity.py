"""Real Linux Tk sidebar plus first-party HTTP/SQLite with same-title conversations."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from threading import Event
from unittest.mock import patch

from assistant_desktop import BASE, AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "requires native X11")
class ChatListContinuity(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "ordinary.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.ids = []
            for i in range(74):
                tid = store.new_thread("同名会话")["id"]
                self.ids.insert(0, tid)
                store.append(tid, "user", f"记录 {tid}")

    @staticmethod
    def click_row(app, i):
        box = app.threads
        box.see(i)
        app.root.update_idletasks()
        _, y, _, h = box.bbox(i)
        box.focus_force()
        box.event_generate("<ButtonPress-1>", x=7, y=y+h//2)
        box.event_generate("<ButtonRelease-1>", x=7, y=y+h//2)

    def test_new_thread_arrives_then_down_uses_displayed_conversation(self):
        step = 0
        target, adjacent = self.ids[35:37]
        draft = "这条只属于原会话的未发草稿"

        def driver(app):
            nonlocal step
            if not app.snapshot or app.active:
                return False
            box = app.threads
            if step == 0:
                self.click_row(app, 35)
            elif step == 1:
                self.assertEqual(app.chat_id, target)
                self.assertIn(target, app.history.get("1.0", "end-1c"))
                app.compose.insert("1.0", draft)
                app.api.request(BASE + "/threads", {"title": "同名会话"})
                app.refresh()
            elif step == 2:
                self.assertEqual(len(app.thread_rows), 75)
                self.assertEqual(app.chat_id, target)
                self.assertEqual(box.curselection(), (36,))
                box.event_generate("<KeyPress-Down>")
            elif step == 3:
                self.assertEqual(app.chat_id, adjacent, "Down jumped to an unrelated conversation after poll")
                self.assertEqual(box.curselection(), (37,))
                self.assertIn(adjacent, app.history.get("1.0", "end-1c"))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                box.event_generate("<KeyPress-Up>")
            else:
                self.assertEqual(app.chat_id, target)
                self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
                return True
            step += 1
            return False
        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_browsing_other_rows_does_not_snap_back_on_snapshot(self):
        step = 0
        top = None
        def driver(app):
            nonlocal step, top
            if not app.snapshot or app.active:
                return False
            box = app.threads
            if step == 0:
                app.compose.insert("1.0", "当前会话草稿")
                box.yview(40)
                app.root.update_idletasks()
                self.assertIsNone(box.bbox(0))
                top = app.thread_rows[box.nearest(0)]["id"]
                self.assertNotEqual(top, self.ids[0])
                app.api.request(BASE + "/threads", {"title": "同名会话"})
                app.refresh()
            else:
                self.assertEqual(app.thread_rows[box.nearest(0)]["id"], top, "poll scrolled away from browsing position")
                self.assertEqual(app.chat_id, self.ids[0])
                self.assertEqual(box.curselection(), (1,))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "当前会话草稿")
                self.assertIn(self.ids[0], app.history.get("1.0", "end-1c"))
                return True
            step += 1
            return False
        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_multiline_draft_selection_and_caret_survive_same_title_sidebar(self):
        a, b = self.ids[35:37]
        first, second = "草稿甲\n改写本词\n结尾", "草稿乙\n中间"
        posts, stage = [], 0
        real_request = AssistantAPI.request

        def observe(client, path, data=None, **kwargs):
            if data is not None:
                posts.append(path)
            return real_request(client, path, data, **kwargs)

        def driver(app):
            nonlocal stage
            if not app.snapshot or app.active:
                return False
            editor = app.compose
            if stage == 0:
                self.click_row(app, 35)
            elif stage == 1:
                self.assertEqual(app.chat_id, a)
                editor.focus_force()
                editor.insert("1.0", first)
                editor.mark_set("insert", "2.2")
                editor.event_generate("<Shift-Right>")
                editor.event_generate("<Shift-Right>")
                self.assertEqual(editor.get("sel.first", "sel.last"), "本词")
                self.click_row(app, 36)
            elif stage == 2:
                self.assertEqual(app.chat_id, b)
                self.assertFalse(editor.tag_ranges("sel"))
                editor.focus_force()
                editor.insert("1.0", second)
                editor.mark_set("insert", "2.1")
                self.click_row(app, 35)
            elif stage == 3:
                self.assertEqual(app.chat_id, a)
                editor.focus_force()
                self.assertEqual(editor.get("1.0", "end-1c"), first)
                self.assertEqual(tuple(map(str, editor.tag_ranges("sel"))), ("2.2", "2.4"))
                editor.event_generate("<Shift-Left>")
                self.assertEqual(editor.get("sel.first", "sel.last"), "本")
                editor.event_generate("<Shift-Right>")
                editor.event_generate("<KeyPress-x>")
                self.assertEqual(editor.get("1.0", "end-1c"), "草稿甲\n改写x\n结尾")
                self.click_row(app, 36)
            else:
                self.assertEqual(app.chat_id, b)
                editor.focus_force()
                self.assertFalse(editor.tag_ranges("sel"))
                editor.event_generate("<KeyPress-y>")
                self.assertEqual(editor.get("1.0", "end-1c"), "草稿乙\n中y间")
                self.assertEqual(posts, [])
                for identifier in (a, b):
                    messages = app.api.request(BASE + "/threads/" + identifier)["messages"]
                    self.assertEqual([m["text"] for m in messages], [f"记录 {identifier}"])
                return True
            stage += 1
            return False

        with patch.object(AssistantAPI, "request", observe):
            native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_unbound_draft_keeps_replacement_range_after_checking_history(self):
        raw = "明日安排\n联系东库核对\n备注保持"
        saved = self.ids[1]
        writes = []
        real_request = AssistantAPI.request
        step = 0

        def observe(client, path, data=None, **kwargs):
            if data is not None:
                writes.append(path)
            return real_request(client, path, data, **kwargs)

        def driver(app):
            nonlocal step
            if not app.snapshot or app.active:
                return False
            editor = app.compose
            if step == 0:
                self.assertEqual(app.chat_id, self.ids[0])
                app.new_draft_button.invoke()
            elif step == 1:
                self.assertIsNone(app.chat_id)
                editor.focus_force()
                editor.update()
                editor.insert("1.0", raw)
                editor.mark_set("insert", "2.4")
                editor.event_generate("<Shift-Left>")
                editor.event_generate("<Shift-Left>")
                self.assertEqual(editor.get("sel.first", "sel.last"), "东库")
                self.click_row(app, 1)
            elif step == 2:
                self.assertEqual(app.chat_id, saved)
                self.assertIn(saved, app.history.get("1.0", "end-1c"))
                self.assertEqual(editor.get("1.0", "end-1c"), "")
                self.assertFalse(editor.tag_ranges("sel"))
                app.new_draft_button.invoke()
            else:
                self.assertIsNone(app.chat_id)
                self.assertEqual(app.threads.curselection(), ())
                self.assertEqual(editor.get("1.0", "end-1c"), raw)
                self.assertEqual(tuple(map(str, editor.tag_ranges("sel"))), ("2.2", "2.4"))
                self.assertEqual(editor.index("insert"), "2.2")
                editor.focus_force()
                editor.update()
                editor.event_generate("<Shift-Right>")
                self.assertEqual(editor.get("sel.first", "sel.last"), "库")
                editor.event_generate("<Shift-Left>")
                editor.event_generate("<KeyPress-x>")
                self.assertEqual(editor.get("1.0", "end-1c"), "明日安排\n联系x核对\n备注保持")
                self.assertEqual(writes, [])
                self.assertEqual(len(app.api.request(BASE)["threads"]), len(self.ids))
                return True
            step += 1
            return False

        with patch.object(AssistantAPI, "request", observe):
            native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)

    def test_undo_is_local_to_the_visible_chat_draft(self):
        step = 0
        a, b = self.ids[35:37]
        secret = "仅甲会话可见的未发送草稿"
        other = "仅乙会话草稿"

        def undo(app):
            app.compose.focus_force()
            app.compose.event_generate("<<Undo>>")

        def driver(app):
            nonlocal step
            if not app.snapshot or app.active:
                return False
            if step == 0:
                self.click_row(app, 35)
            elif step == 1:
                self.assertEqual(app.chat_id, a)
                app.compose.insert("1.0", secret)
                self.click_row(app, 36)
            elif step == 2:
                self.assertEqual(app.chat_id, b)
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                undo(app)
            elif step == 3:
                self.assertEqual(app.compose.get("1.0", "end-1c"), "",
                                 "Undo in the second chat must never expose the first chat's draft")
                self.assertEqual(app.typed[a], secret)
                # Undo still works for ordinary edits made in this conversation.
                app.compose.insert("1.0", other)
                undo(app)
            elif step == 4:
                self.assertEqual(app.compose.get("1.0", "end-1c"), "")
                app.compose.insert("1.0", other)
                self.click_row(app, 35)
            elif step == 5:
                self.assertEqual(app.chat_id, a)
                self.assertEqual(app.compose.get("1.0", "end-1c"), secret)
                undo(app)
            elif step == 6:
                self.assertEqual(app.compose.get("1.0", "end-1c"), secret)
                self.click_row(app, 36)
            else:
                self.assertEqual(app.chat_id, b)
                self.assertEqual(app.compose.get("1.0", "end-1c"), other)
                for ident in (a, b):
                    record = app.api.request(BASE + "/threads/" + ident)
                    self.assertEqual([m["text"] for m in record["messages"]], [f"记录 {ident}"])
                return True
            step += 1
            return False

        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)


    def test_bound_new_thread_receipt_does_not_steal_later_selection(self):
        from tkinter import simpledialog

        for scenario in ("switch", "return", "unchanged"):
            with self.subTest(scenario=scenario):
                a, b = self.ids[35:37]
                submitted = "新建独立会话-" + scenario
                draft_a, draft_b = "甲未发草稿", "乙未发草稿"
                posts, created = [], []
                held, release = Event(), Event()
                original = AssistantAPI.request
                step = 0

                def wire(client, path, data=None, **kwargs):
                    reply = original(client, path, data, **kwargs)
                    if data is not None:
                        posts.append((path, data))
                    if path == BASE + "/threads" and data == {"title": submitted}:
                        created.append(reply["thread"]["id"] if "thread" in reply else reply["id"])
                        held.set()
                        if not release.wait(8):
                            raise AssertionError("held create receipt was never released")
                    return reply

                def select(app, ident):
                    self.click_row(app, next(i for i, row in enumerate(app.thread_rows)
                                             if row["id"] == ident))

                def driver(app):
                    nonlocal step
                    if not app.snapshot:
                        return False
                    if step == 0:
                        if app.active:
                            return False
                        select(app, a)
                    elif step == 1:
                        if app.active or app.chat_id != a:
                            return False
                        app.compose.delete("1.0", "end")
                        app.compose.insert("1.0", draft_a)
                        with patch.object(simpledialog, "askstring", return_value=submitted):
                            app.new_button.invoke()
                    elif step == 2:
                        if not held.is_set():
                            return False
                        if scenario != "unchanged":
                            select(app, b)
                    elif step == 3:
                        if scenario != "unchanged":
                            if app.chat_id != b:
                                return False
                            app.compose.delete("1.0", "end")
                            app.compose.insert("1.0", draft_b)
                            if scenario == "return":
                                select(app, a)
                        release.set()
                    else:
                        if app.active:
                            return False
                        new, = created
                        self.assertIn(new, [r["id"] for r in app.thread_rows])
                        expected = {"switch": b, "return": a, "unchanged": new}[scenario]
                        expected_draft = {"switch": draft_b, "return": draft_a, "unchanged": ""}[scenario]
                        self.assertEqual(app.chat_id, expected, "late creation receipt moved current selection")
                        self.assertEqual(app.compose.get("1.0", "end-1c"), expected_draft)
                        self.assertEqual(app.api.request(BASE + "/threads/" + new)["messages"], [])
                        self.assertEqual(posts, [(BASE + "/threads", {"title": submitted})])
                        return True
                    step += 1
                    return False

                try:
                    with patch.object(AssistantAPI, "request", wire):
                        native.OrdinaryMemoryNative().run_app(self.db, driver, discard_verified_text=True)
                finally:
                    release.set()
