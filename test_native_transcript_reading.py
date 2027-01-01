"""A long conversation remains readable across exact local history refreshes."""
import gc
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from test_task_alerts import running_service


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform in ("win32", "darwin"), "native display required")
class NativeTranscriptReading(unittest.TestCase):
    def settle(self, predicate):
        end = monotonic() + 5
        while monotonic() < end:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("native transcript did not settle")

    def setUp(self):
        import tkinter as tk
        gc.collect()
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        self.dir = self.enterContext(TemporaryDirectory())
        self.api = AssistantAPI(self.enterContext(running_service(Path(self.dir) / "synthetic.sqlite")))
        self.a, self.b = [self.api.request(BASE + "/threads", {"title": "同名笔记"})["id"] for _ in range(2)]
        self.long = "\n".join(f"第 {n:03d} 行 本地合成阅读资料" for n in range(100))
        self.api.chat(self.a, self.long)
        self.api.chat(self.b, self.long + "\nB 私有末行")
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("native display required")
        self.addCleanup(self.destroy)
        with patch.object(AssistantWindow, "tick", lambda _app: None):
            self.app = AssistantWindow(self.root, self.api)
        self.settle(lambda: self.app.snapshot and not self.app.active)
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.h = self.app.history

    def destroy(self):
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()

    def mark_reading(self):
        self.h.yview("35.0")
        self.h.tag_add("sel", "36.0", "36.end")
        self.h.focus_force()
        self.root.update()
        self.assertLess(self.h.yview()[1], .9)
        return self.witness()

    def witness(self):
        sel = self.h.tag_ranges("sel")
        return self.h.index("@3,3"), tuple(map(str, sel)), self.h.get(*sel) if sel else None

    def refresh(self):
        # The real Refresh control also reloads the exact conversation.
        self.app.refresh(True)
        self.settle(lambda: not self.app.active)
        self.assertEqual(self.h.cget("state"), "disabled")

    def test_keyboard_reader_can_enter_page_leave_and_return_without_sending(self):
        # Use the real focus order, not a forced focus on the transcript.
        self.root.geometry("700x500")
        self.app.compose.insert("1.0", "未发送的合成草稿")
        self.root.update()
        reader = self.h
        before = reader.get("1.0", "end-1c")
        previous = reader.tk_focusPrev()
        previous.focus_force()
        self.root.update()
        def key(sequence):
            self.root.focus_get().event_generate(sequence)
            self.root.update()
        with patch.object(self.api, "request", side_effect=AssertionError("reader is local")) as request:
            key("<Tab>")
            self.assertIs(self.root.focus_get(), reader, "Tab skips the visible transcript")
            key("<Control-Home>")
            first = reader.yview()[0]
            key("<Next>")
            self.assertGreater(reader.yview()[0], first)
            key("<Prior>")
            self.assertLessEqual(reader.yview()[0], first + .02)
            key("<Control-Home>")
            key("<Shift-Right>")
            selected = reader.tag_ranges("sel")
            self.assertTrue(selected)
            self.assertEqual(reader.get(*selected), before[:1])
            key("<KeyPress-z>")
            self.assertEqual(reader.get("1.0", "end-1c"), before)
            key("<Tab>")
            self.assertIsNot(self.root.focus_get(), reader)
            key("<Shift-Tab>")
            self.assertIs(self.root.focus_get(), reader)
            key("<Shift-Tab>")
            self.assertIs(self.root.focus_get(), previous)
            request.assert_not_called()
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "未发送的合成草稿")
        self.assertEqual(reader.cget("state"), "disabled")

    def test_refresh_preserves_the_visible_line_and_selected_text(self):
        before = self.mark_reading()
        self.refresh()
        self.assertEqual(self.witness(), before)
        self.assertIs(self.root.focus_get(), self.h)

    def test_toolbar_refresh_keeps_active_excerpt_visible_when_long_reply_arrives(self):
        # Start at the bottom, with the last visible text selected for copying.
        # A scroll check alone cannot distinguish this from following the tail.
        reader = self.h
        draft = "独立的未发草稿"
        self.app.compose.insert("1.0", draft)
        reader.focus_force()
        reader.mark_set("insert", "end-3c")
        reader.see("end")
        self.root.update()
        reader.event_generate("<Shift-Left>")
        self.root.update()
        selected = tuple(map(str, reader.tag_ranges("sel")))
        self.assertEqual(len(selected), 2)
        excerpt = reader.get(*selected)
        self.assertNotEqual(excerpt.strip(), "")
        self.assertIsNotNone(reader.bbox(selected[0]))
        self.assertEqual(reader.yview()[1], 1)
        # Another local client appends to the open conversation.
        self.api.chat(self.a, "\n".join(f"新到第 {i} 行" for i in range(90)))

        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        refresh = next(w for w in walk(self.root) if w.winfo_class() == "TButton"
                       and w.cget("text") == "刷新")
        with patch.object(self.api, "request", wraps=self.api.request) as requests:
            refresh.invoke()
            self.settle(lambda: not self.app.active)
            self.assertIn("新到第 89 行", reader.get("1.0", "end"))
            self.assertEqual(tuple(map(str, reader.tag_ranges("sel"))), selected)
            self.assertIsNotNone(reader.bbox(selected[0]), "刷新把正在摘录的文字卷出视野")
            reader.event_generate("<<Copy>>")
            self.root.update()
            self.assertEqual(reader.clipboard_get(), excerpt)
            self.assertTrue(self.app._latest_button.winfo_viewable())
            self.app._latest_button.invoke()
            self.root.update()
            self.assertEqual(reader.yview()[1], 1)
            self.assertFalse(reader.tag_ranges("sel"))
            self.assertTrue(all(len(call.args) == 1 and not call.kwargs.get("data")
                                for call in requests.call_args_list))
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), draft)

    def test_append_keeps_older_reading_position_but_follows_when_at_tail(self):
        before = self.mark_reading()
        self.api.chat(self.a, "新到的本地记录甲")
        self.refresh()
        self.assertIn("新到的本地记录甲", self.h.get("1.0", "end"))
        self.assertEqual(self.witness(), before)
        self.h.tag_remove("sel", "1.0", "end")
        self.h.see("end")
        self.root.update()
        self.assertEqual(self.h.yview()[1], 1)
        self.api.chat(self.a, "新到的本地记录乙\n" * 20)
        self.refresh()
        self.assertEqual(self.h.yview()[1], 1)

    def test_new_message_affordance_reveals_tail_without_a_request_or_resend(self):
        self.mark_reading()
        self.api.chat(self.a, "只看最新消息")
        self.refresh()
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        button = next((w for w in walk(self.root) if w.winfo_class() == "TButton"
                       and w.cget("text") == "查看新消息"), None)
        self.assertIsNotNone(button)
        self.assertTrue(button.winfo_viewable())
        with patch.object(self.api, "request", side_effect=AssertionError("must be local")) as get, \
                patch.object(self.api, "chat_post", side_effect=AssertionError("must not resend")) as post:
            button.invoke()
            self.root.update()
            self.assertEqual(self.h.yview()[1], 1)
            self.assertFalse(button.winfo_ismapped())
            self.assertIs(self.root.focus_get(), self.h)
            get.assert_not_called()
            post.assert_not_called()
        self.mark_reading()
        self.api.chat(self.a, "第二条新消息")
        self.refresh()
        self.assertTrue(button.winfo_viewable())
        self.h.see("end")
        self.root.update()
        self.assertFalse(button.winfo_ismapped())

    def test_jump_to_newest_message_moves_keyboard_reading_point_as_well_as_scroll(self):
        # Re-enter an ordinary same-title thread, then use the actual keyboard
        # reader. Mouse wheel / tag manipulation alone never moves Tk's insert.
        self.root.geometry("700x500")
        self.app.activate(self.b)
        self.settle(lambda: not self.app.active)
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.app.compose.insert("1.0", "切回后的未发草稿")
        reader = self.h
        reader.focus_force()
        self.root.update()
        reader.event_generate("<Control-Home>")
        for _ in range(5):
            reader.event_generate("<Down>")
        self.root.update()
        old_point = reader.index("insert")
        self.assertLess(reader.yview()[1], .6)
        self.api.chat(self.a, "合成的新末行：乙")
        self.refresh()
        self.assertEqual(reader.index("insert"), old_point)
        button = self.app._latest_button
        self.assertTrue(button.winfo_viewable())
        with patch.object(self.api, "request", side_effect=AssertionError("local navigation only")) as request:
            button.invoke()
            self.root.update()
            self.assertIs(self.root.focus_get(), reader)
            self.assertEqual(reader.yview()[1], 1)
            reader.event_generate("<Shift-Left>")
            self.root.update()
            selected = reader.tag_ranges("sel")
            self.assertTrue(selected)
            self.assertEqual(reader.get(*selected), reader.get("end-4c", "end-3c"))
            self.assertNotEqual(reader.get(*selected), "\n")
            self.assertGreater(reader.yview()[0], .7, "first keyboard selection jumped back to the previous message")
            request.assert_not_called()
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "切回后的未发草稿")

    def test_same_title_other_thread_clears_selection_and_opens_its_own_tail(self):
        self.mark_reading()
        self.app.activate(self.b)
        self.settle(lambda: not self.app.active)
        self.assertFalse(self.h.tag_ranges("sel"))
        self.assertEqual(self.h.yview()[1], 1)
        self.assertIn("B 私有末行", self.h.get("1.0", "end"))
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.assertNotIn("B 私有末行", self.h.get("1.0", "end"))
        self.assertFalse(self.h.tag_ranges("sel"))

    def test_replacement_must_redraw_not_apply_a_stale_selection(self):
        self.mark_reading()
        # An authoritative non-prefix snapshot, e.g. a restored/replaced history.
        rows = self.api.request(thread_path(self.a))["messages"]
        revised = [dict(m, text="替换后的本地原文") if m["role"] == "user" else m for m in rows]
        self.app.write_history(revised)
        self.root.update()
        self.assertNotIn("第 035 行", self.h.get("1.0", "end"))
        self.assertIn("替换后的本地原文", self.h.get("1.0", "end"))
        self.assertFalse(self.h.tag_ranges("sel"))

    def test_copy_complete_conversation_without_selecting_or_editing_a_draft(self):
        reader = self.h
        draft = "待核对原文：东馆"
        copy_all = "<Command-a>" if self.root.tk.call("tk", "windowingsystem") == "aqua" else "<Control-a>"
        self.app.compose.insert("1.0", draft)
        self.app.compose.tag_add("sel", "1.6", "1.end")
        self.app.compose.mark_set("insert", "1.6")

        def copy_loaded():
            with patch.object(self.api, "request", side_effect=AssertionError("local reading only")) as request:
                reader.focus_force()
                self.root.update()
                reader.mark_set("insert", "5.4")
                reader.event_generate(copy_all)
                self.root.update()
                selected = reader.tag_ranges("sel")
                self.assertTrue(selected, "Select All did not select the loaded conversation")
                text = reader.get(*selected)
                # Keep all visible headings and bodies, not Tk's final
                # character or the two display separators after the last row.
                self.assertEqual(text, reader.get("1.0", "end-3c"))
                reader.event_generate("<<Copy>>")
                self.root.update()
                self.assertEqual(reader.clipboard_get(), text)
                reader.event_generate("<Shift-Left>")
                self.root.update()
                self.assertEqual(reader.get("sel.first", "sel.last"), text[:-1])
                request.assert_not_called()
                return text

        self.assertIn("第 099 行", copy_loaded())
        self.assertNotIn("B 私有末行", reader.clipboard_get())
        self.assertEqual(self.app.compose.get("sel.first", "sel.last"), "东馆")
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), draft)
        self.app.activate(self.b)
        self.settle(lambda: not self.app.active)
        self.assertFalse(reader.tag_ranges("sel"))
        second = copy_loaded()
        self.assertIn("B 私有末行", second)
        self.assertNotIn(draft, second)
