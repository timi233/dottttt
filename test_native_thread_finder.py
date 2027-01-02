"""Ordinary native chat: title and displayed identifier local discovery, deliberate exact thread opening."""
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path
from test_task_alerts import running_service


@unittest.skipUnless(os.environ.get("DISPLAY"), "native display required")
class NativeThreadFinder(unittest.TestCase):
    def settle(self, predicate):
        end = monotonic() + 5
        while monotonic() < end:
            self.root.update()
            if predicate():
                return
            sleep(.01)
        self.fail("native chat did not settle")

    def setUp(self):
        import tkinter as tk
        # A Tk interpreter must only be collected on its UI thread.
        gc.collect()
        if gc.isenabled():
            gc.disable()
            self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        db = Path(self.enterContext(TemporaryDirectory())) / "synthetic.sqlite"
        self.api = AssistantAPI(self.enterContext(running_service(db)))
        prefix = "同一份长标题" * 6
        create = lambda title: self.api.request(BASE + "/threads", {"title": title})["id"]
        self.a = create(prefix + "阶段 ALPHA")
        self.b = create(prefix + "阶段 BETA")
        self.c = create(prefix + "阶段 BETA")
        self.root = tk.Tk()
        # Exclude unrelated periodic overview polling from the per-click network witness.
        with patch.object(AssistantWindow, "tick", lambda _app: None):
            self.app = AssistantWindow(self.root, self.api)
        self.addCleanup(self.destroy)
        self.settle(lambda: len(self.app.thread_rows) == 3 and not self.app.active)
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.app.compose.insert("1.0", "只留在 A 的草稿")
        self.paths = []
        original = self.api.request
        def record(path, data=None, **kw):
            self.paths.append((path, data))
            return original(path, data, **kw)
        self.api.request = record

    def destroy(self):
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        self.root.destroy()

    def show(self):
        def walk(w):
            yield w
            for child in w.winfo_children():
                yield from walk(child)
        button = next((w for w in walk(self.root) if w.winfo_class() == "TButton"
                       and w.cget("text") == "查找会话…"), None)
        self.assertIsNotNone(button, "同样的截短标题没有本地查找入口")
        button.invoke()
        window, = [w for w in self.root.winfo_children() if w.winfo_class() == "Toplevel"]
        controls = list(walk(window))
        find = lambda klass: next(w for w in controls if w.winfo_class() == klass)
        open_selected = next(w for w in controls if w.winfo_class() == "TButton" and w.cget("text") == "打开会话")
        return window, find("TEntry"), find("Listbox"), open_selected

    def test_replace_own_multiline_draft_with_select_all(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("X11 Text key bindings")
        self.root.geometry("700x500")
        self.root.update()
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (700, 500))
        editor = self.app.compose
        self.app.activate(self.b)
        self.settle(lambda: self.app.chat_id == self.b and not self.app.active)
        editor.insert("1.0", "留在 B，不要改")
        self.app.activate(self.a)
        self.settle(lambda: self.app.chat_id == self.a and not self.app.active)
        self.assertTrue(all(data is None for _, data in self.paths))
        self.paths.clear()
        editor.focus_force()
        self.root.update()
        draft = "第一段只在 A\n中段准备改写\n最后的要求👩‍🔬"
        editor.delete("1.0", "end")
        editor.insert("1.0", draft)
        editor.mark_set("insert", "2.2")
        editor.event_generate("<Control-a>")
        self.root.update()
        self.assertEqual(tuple(map(str, editor.tag_ranges("sel"))),
                         ("1.0", editor.index("end-1c")), "select-all did not select precisely the whole draft")
        editor.event_generate("<KeyPress-x>")
        self.root.update()
        self.assertEqual(editor.get("1.0", "end-1c"), "x")
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.paths, [], "editing a local draft must not send or fetch anything")
        for ident, body in ((self.b, "留在 B，不要改"), (self.a, "x")):
            self.app.activate(ident)
            self.settle(lambda: self.app.chat_id == ident and not self.app.active)
            self.assertEqual(editor.get("1.0", "end-1c"), body)
        self.assertTrue(all(data is None for _, data in self.paths))

    def test_search_cancel_and_open_one_of_two_same_title_threads(self):
        # Ordinary rows now carry an exact, visible identity cue as well.
        # The finder must still match the full unshortened titles.
        self.assertEqual(len(set(self.app.threads.get(0, "end"))), 3)
        for i, row in enumerate(self.app.thread_rows):
            self.assertTrue(self.app.threads.get(i).startswith(row["id"][:8]))
        w, query, rows, open_selected = self.show()
        query.insert("end", "bEtA")
        self.root.update()
        self.assertEqual(rows.size(), 2)
        self.assertNotEqual(rows.get(0), rows.get(1))  # identical titles still distinguishable
        self.assertFalse(rows.curselection())
        self.assertTrue(open_selected.instate(["disabled"]))
        w.event_generate("<Escape>")
        self.settle(lambda: not w.winfo_exists())
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")
        self.assertEqual(self.paths, [])
        w, query, rows, open_selected = self.show()
        query.insert("end", "bEtA")
        self.root.update()
        targets = [r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA")]
        rows.selection_set(1)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertEqual(self.paths, [])
        self.assertTrue(open_selected.instate(["!disabled"]))
        open_selected.invoke()
        self.settle(lambda: self.app.chat_id == targets[1] and not self.app.active)
        self.assertFalse(w.winfo_exists())
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "")
        self.assertNotIn("只留在 A 的草稿", self.app.history.get("1.0", "end-1c"))
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(targets[1])) and data is None for path, data in self.paths))
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_two_long_unsent_drafts_keep_independent_off_caret_reading_positions(self):
        # Two equal captions: use their ordinary sidebar rows, never open a
        # replacement by title. A user can scroll above the insertion point
        # to compare earlier notes without moving their typing cursor.
        self.root.geometry("740x620")
        self.root.update()
        compose = self.app.compose

        def visit(ident):
            idx = next(i for i, row in enumerate(self.app.thread_rows) if row["id"] == ident)
            box = self.app.threads
            box.focus_force()
            self.root.update()
            box.selection_clear(0, "end")
            box.selection_set(idx)
            box.event_generate("<<ListboxSelect>>")
            self.settle(lambda: self.app.chat_id == ident and not self.app.active)

        expected = {}
        for ident, label, line in ((self.b, "北区", 29), (self.c, "南区", 63)):
            visit(ident)
            body = "\n".join(f"{label}草稿第{i}行" for i in range(1, 91))
            compose.insert("1.0", body)
            compose.mark_set("insert", "end-1c")
            compose.yview(f"{line}.0")
            self.root.update()
            self.assertIsNone(compose.bbox("insert"))
            top = compose.index("@0,0")
            self.assertEqual(top, f"{line}.0")
            expected[ident] = body, top, compose.index("insert")

        for ident in (self.b, self.c):
            visit(ident)
            body, top, caret = expected[ident]
            self.assertEqual(compose.get("1.0", "end-1c"), body)
            self.assertEqual(compose.index("insert"), caret)
            self.assertEqual(compose.index("@0,0"), top,
                             "switching back discarded the draft reading point")
            self.assertIsNone(compose.bbox("insert"))
            self.assertFalse(compose.tag_ranges("sel"))
        self.assertTrue(self.paths)
        self.assertTrue(all(data is None and any(path.startswith(thread_path(ident))
                            for ident in expected) for path, data in self.paths))

    def test_new_draft_restores_reading_line_after_visiting_saved_chat(self):
        # Before sending the first message, the user scrolls up to compare
        # their notes with an existing conversation. The first-send view is
        # not a saved chat; visiting it again must not jump to its last line.
        self.root.geometry("740x620")
        self.root.update()
        app, editor = self.app, self.app.compose
        app.new_draft_button.invoke()
        self.root.update()
        self.assertIsNone(app.chat_id)
        body = "\n".join(f"未发送的计划 · 第{i}行" for i in range(1, 91))
        editor.insert("1.0", body)
        editor.mark_set("insert", "end-1c")
        editor.yview("23.0")
        self.root.update()
        self.assertEqual(editor.index("@0,0"), "23.0")
        self.assertIsNone(editor.bbox("insert"))
        caret = editor.index("insert")

        row = next(i for i, item in enumerate(app.thread_rows) if item["id"] == self.a)
        box = app.threads
        box.see(row)
        self.root.update()
        _, y, _, height = box.bbox(row)
        box.event_generate("<ButtonPress-1>", x=8, y=y + height // 2)
        box.event_generate("<ButtonRelease-1>", x=8, y=y + height // 2)
        self.settle(lambda: app.chat_id == self.a and not app.active)
        self.assertEqual(editor.get("1.0", "end-1c"), "只留在 A 的草稿")
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(self.a)) and data is None
                            for path, data in self.paths))
        self.paths.clear()

        app.new_draft_button.invoke()
        self.root.update()
        self.assertIsNone(app.chat_id)
        self.assertEqual(editor.get("1.0", "end-1c"), body)
        self.assertEqual(editor.index("insert"), caret)
        self.assertEqual(editor.index("@0,0"), "23.0", "新草稿的阅读位置被重置到末尾")
        self.assertIsNone(editor.bbox("insert"))
        self.assertEqual(self.paths, [])

    def test_keyboard_reads_selected_identity_in_same_name_results(self):
        w, query, rows, go = self.show()
        w.geometry("360x235")
        self.root.update()
        query.focus_force()
        query.insert("end", "BETA")
        query.event_generate("<Down>")
        self.root.update()
        targets = [r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA")]
        self.assertEqual(len(targets), 2)
        for i, ident in enumerate(targets):
            if i:
                self.assertIs(w.focus_get(), rows)
                rows.event_generate("<Down>")
                self.root.update()
            self.assertEqual(rows.curselection(), (i,))
            rows.event_generate("<Tab>")
            self.root.update()
            detail = w.focus_get()
            self.assertEqual(detail.winfo_class(), "Text", "Tab from a result should read its identity")
            self.assertEqual(detail.get("1.0", "1.end"), "会话编号：" + ident)
            self.assertEqual(detail.cget("state"), "disabled")
            for _ in range(len("会话编号：")):
                detail.event_generate("<Right>")
            for _ in range(len(ident)):
                detail.event_generate("<Shift-Right>")
            self.root.update()
            self.assertEqual(detail.get("sel.first", "sel.last"), ident)
            self.assertTrue(go.instate(["!disabled"]))
            detail.event_generate("<Tab>")
            self.root.update()
            self.assertIs(w.focus_get(), go)
            reverse = ("<ISO_Left_Tab>" if self.root.tk.call("tk", "windowingsystem") == "x11"
                       else "<Shift-Tab>")
            go.event_generate(reverse)
            self.root.update()
            self.assertIs(w.focus_get(), detail)
            detail.event_generate(reverse)
            self.root.update()
            self.assertIs(w.focus_get(), rows)
        w.event_generate("<Escape>")
        self.settle(lambda: not w.winfo_exists())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_copy_complete_reviewed_identity_without_opening_either_match(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("stock X11 Text key bindings")
        w, query, rows, go = self.show()
        self.settle(w.winfo_viewable)
        query.focus_force()
        self.settle(lambda: w.focus_get() is query)
        query.insert(0, "BETA")
        query.event_generate("<Down>")
        self.root.update()
        rows.event_generate("<Down>")
        self.root.update()
        ids = [r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA")]
        self.assertEqual(rows.curselection(), (1,))
        rows.event_generate("<Tab>")
        self.root.update()
        reader = w.focus_get()
        self.assertEqual(reader.winfo_class(), "Text")
        body = reader.get("1.0", "end-1c")
        self.assertIn("会话编号：" + ids[1], body)
        self.assertNotIn(ids[0], body)
        self.assertIn("阶段 BETA", body)
        self.assertEqual(reader.cget("state"), "disabled")
        reader.mark_set("insert", "2.3")
        reader.event_generate("<Control-a>")
        self.root.update()
        self.assertEqual(tuple(map(str, reader.tag_ranges("sel"))),
                         ("1.0", reader.index("end-1c")), "full selected thread summary was not selected")
        reader.event_generate("<Control-c>")
        self.root.update()
        self.assertEqual(reader.clipboard_get(), body)
        self.assertEqual(rows.curselection(), (1,))
        self.assertTrue(go.instate(["!disabled"]))
        w.event_generate("<Escape>")
        self.settle(lambda: not w.winfo_exists())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_keyboard_shortcut_query_down_return_opens_exact_match_without_search_io(self):
        self.app.threads.focus_force()
        self.root.update()
        self.app.threads.event_generate("<Control-f>")
        self.root.update()
        entry = self.root.focus_get()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.winfo_class(), "TEntry")
        entry.insert(0, "阶段 aLphA")
        entry.event_generate("<Down>")
        self.root.update()
        box = self.root.focus_get()
        self.assertEqual(box.winfo_class(), "Listbox")
        self.assertEqual(box.curselection(), (0,))
        self.assertEqual(self.paths, [])
        box.event_generate("<Return>")
        self.root.update()
        self.assertIs(self.root.focus_get(), self.app.compose)
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")
        self.assertEqual(self.paths, [])  # already open: no redundant history reload

    def test_keypad_enter_opens_only_reconfirmed_same_title_result(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("distinct X11 keypad Enter")
        win, query, rows, go = self.show()
        self.root.update()
        query.focus_force()
        self.root.update()
        query.insert(0, "阶段 BETA")
        query.event_generate("<Down>")
        self.root.update()
        ids = [r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA")]
        self.assertEqual(len(ids), 2)
        self.assertIs(win.focus_get(), rows)
        self.assertEqual(rows.curselection(), (0,))
        # Selection may change before its detail notification. The first
        # keypad Enter must repaint, never open the stale same-name result.
        rows.selection_clear(0, "end")
        rows.selection_set(1)
        rows.activate(1)
        rows.event_generate("<KP_Enter>")
        self.root.update()
        self.assertTrue(win.winfo_exists())
        rows.event_generate("<Tab>")
        self.root.update()
        detail = win.focus_get()
        self.assertEqual(detail.winfo_class(), "Text")
        self.assertEqual(detail.get("1.0", "1.end"), "会话编号：" + ids[1])
        detail.event_generate("<ISO_Left_Tab>")
        self.root.update()
        self.assertIs(win.focus_get(), rows)
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.paths, [])
        rows.event_generate("<KP_Enter>")
        self.settle(lambda: not win.winfo_exists() and not self.app.active)
        self.assertEqual(self.app.chat_id, ids[1])
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(ids[1])) and data is None for path, data in self.paths))

    def test_reenter_results_keeps_reviewed_same_title_conversation_in_view(self):
        # A short look back at the search terms must not quietly substitute
        # the first of several identical titles for the one already reviewed.
        peer = AssistantAPI(self.api.port)
        title = "返程核对 单号"
        for _ in range(10):
            peer.request(BASE + "/threads", {"title": title})
        self.app.refresh(False)
        self.settle(lambda: len(self.app.thread_rows) == 13 and not self.app.active)
        targets = [row["id"] for row in self.app.thread_rows if row["title"] == title]
        self.paths.clear()
        w, query, rows, go = self.show()
        w.geometry("360x235")
        self.root.update()
        query.focus_force()
        query.insert(0, title)
        query.event_generate("<Down>")
        self.root.update()
        for _ in range(8):
            rows.event_generate("<Down>")
            self.root.update()
        self.assertEqual(rows.curselection(), (8,))
        self.assertIsNotNone(rows.bbox(8))
        self.assertTrue(go.instate(["!disabled"]))
        reverse = ("<ISO_Left_Tab>" if self.root.tk.call("tk", "windowingsystem") == "x11"
                   else "<Shift-Tab>")
        rows.event_generate(reverse)
        self.root.update()
        self.assertIs(w.focus_get(), query)
        self.assertEqual(query.get(), title)
        query.event_generate("<Down>")
        self.root.update()
        self.assertIs(w.focus_get(), rows)
        self.assertEqual(rows.curselection(), (8,))
        self.assertEqual(rows.index("active"), 8)
        self.assertIsNotNone(rows.bbox(8), "reviewed result must be visible")
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.paths, [])
        rows.event_generate("<Return>")
        self.settle(lambda: self.app.chat_id == targets[8] and not self.app.active)
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(targets[8])) and data is None
                            for path, data in self.paths))

    def test_replacing_finder_query_clears_reviewed_result_before_down(self):
        w, query, rows, go = self.show()
        self.settle(w.winfo_viewable)
        query.focus_force()
        self.settle(lambda: w.focus_get() is query)
        query.insert(0, "BETA")
        query.event_generate("<Down>")
        self.root.update()
        rows.event_generate("<Down>")
        self.root.update()
        self.assertEqual(rows.curselection(), (1,))
        query.focus_set()
        query.delete(0, "end")
        query.insert(0, "未匹配标题")
        query.event_generate("<Down>")
        self.root.update()
        self.assertIs(w.focus_get(), query)
        self.assertEqual(rows.size(), 0)
        self.assertTrue(go.instate(["disabled"]))
        query.delete(0, "end")
        query.insert(0, "ALPHA")
        self.root.update()
        self.assertFalse(rows.curselection())
        query.event_generate("<Down>")
        self.root.update()
        self.assertEqual(rows.curselection(), (0,))
        self.assertTrue(rows.get(0).startswith(self.a[:8]))
        self.assertTrue(go.instate(["!disabled"]))
        w.event_generate("<Escape>")
        self.settle(lambda: not w.winfo_exists())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_compact_dialog_renamed_same_id_fails_closed_and_destroys_query_trace(self):
        w, query, rows, go = self.show()
        w.geometry("360x235")
        query.insert("end", "beta")
        self.root.update()
        self.assertTrue(go.winfo_ismapped())
        self.assertLessEqual(go.winfo_rootx() + go.winfo_width(), w.winfo_rootx() + w.winfo_width())
        self.assertLessEqual(go.winfo_rooty() + go.winfo_height(), w.winfo_rooty() + w.winfo_height())
        rows.selection_set(0)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        old = next(r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA"))
        self.app.refresh_thread_list([dict(r, title="已改标题") if r["id"] == old else r for r in self.app.thread_rows])
        go.invoke()
        self.root.update()
        self.assertTrue(w.winfo_exists())
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        self.assertEqual(self.app.chat_id, self.a)
        variable = query.cget("textvariable")
        trace_info = lambda: self.root.tk.call("trace", "info", "variable", variable)
        self.assertTrue(trace_info())
        w.destroy()
        self.root.update()
        self.assertFalse(trace_info())
        self.assertIsNone(self.app._finder_window)
        self.assertEqual(self.paths, [])

    def test_stale_selected_identity_never_opens_replacement_and_miss_has_no_writes(self):
        w, query, rows, go = self.show()
        query.insert("end", "NO MATCH")
        self.root.update()
        self.assertEqual(rows.size(), 0)
        self.assertTrue(go.instate(["disabled"]))
        query.delete(0, "end")
        query.insert("end", "BETA")
        self.root.update()
        rows.selection_set(0)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        old = next(r["id"] for r in self.app.thread_rows if r["title"].endswith("BETA"))
        self.app.refresh_thread_list([r for r in self.app.thread_rows if r["id"] != old])
        go.invoke()
        self.root.update()
        self.assertEqual(self.app.chat_id, self.a)
        self.assertTrue(w.winfo_exists())
        self.assertEqual(rows.size(), 1)
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_open_finder_receives_new_match_from_overview_without_retyping(self):
        # A second local client created a thread while the owner was looking
        # for it. The ordinary overview has arrived; search is local only.
        w, query, rows, go = self.show()
        query.focus_force()
        query.insert("end", "两端接续")
        self.root.update()
        self.assertEqual(rows.size(), 0)
        self.assertTrue(go.instate(["disabled"]))
        peer = AssistantAPI(self.api.port)
        new = peer.request(BASE + "/threads", {"title": "两端接续：北仓"})["id"]
        self.app.refresh(False)
        self.settle(lambda: any(r["id"] == new for r in self.app.thread_rows) and not self.app.active)
        self.assertEqual(rows.size(), 1, "side rail loaded the thread but the open finder still says no match")
        self.assertTrue(rows.get(0).startswith(new[:8]))
        self.assertEqual(query.get(), "两端接续")
        self.assertIs(w.focus_get(), query)
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        self.assertEqual(self.paths, [(BASE, None)])
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")
        self.paths.clear()
        query.event_generate("<Down>")
        self.root.update()
        rows.event_generate("<Return>")
        self.settle(lambda: self.app.chat_id == new and not self.app.active)
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(new)) and data is None for path, data in self.paths))

    def test_new_same_name_match_does_not_replace_reviewed_selection_or_detail_range(self):
        w, query, rows, go = self.show()
        query.insert("end", "BETA")
        self.root.update()
        first = next(r for r in self.app.thread_rows if r["title"].endswith("BETA"))
        query.focus_force()
        query.event_generate("<Down>")
        self.root.update()
        rows.event_generate("<Tab>")
        self.root.update()
        detail = w.focus_get()
        self.assertEqual(detail.winfo_class(), "Text")
        self.assertIn(first["id"], detail.get("1.0", "1.end"))
        detail.tag_add("sel", "1.5", "1.end")
        saved = detail.get("sel.first", "sel.last")
        new = AssistantAPI(self.api.port).request(BASE + "/threads", {"title": first["title"]})["id"]
        self.app.refresh(False)
        self.settle(lambda: any(r["id"] == new for r in self.app.thread_rows) and not self.app.active)
        self.assertEqual(rows.size(), 3)
        selected, = rows.curselection()
        self.assertTrue(rows.get(selected).startswith(first["id"][:8]))
        self.assertTrue(rows.get(0).startswith(new[:8]))
        self.assertIs(detail, w.focus_get())
        self.assertEqual(detail.get("sel.first", "sel.last"), saved)
        self.assertTrue(go.instate(["!disabled"]))
        self.assertEqual(self.paths, [(BASE, None)])
        self.paths.clear()
        w.event_generate("<Escape>")
        self.settle(lambda: not w.winfo_exists())
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.chat_id, self.a)

    def test_mixed_width_nonadjacent_terms_find_loaded_titles_only(self):
        # A Chinese input method can leave full-width Latin letters or spaces.
        # A user remembers a project code and topic, not necessarily their order.
        title = "十二月客户记录：ＡＣＭＥ　新版报价讨论"
        target = self.api.request(BASE + "/threads", {"title": title})["id"]
        self.app.refresh(True)
        self.settle(lambda: len(self.app.thread_rows) == 4 and not self.app.active)
        self.paths.clear()
        w, query, rows, go = self.show()
        query.insert("end", " 报价　AcMe  ")
        self.root.update()
        self.assertEqual(rows.size(), 1, "网页版能按简称和主题找到，但原生版显示没有匹配")
        self.assertIn(title, rows.get(0))  # display the original title, never the normalized key
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        self.assertEqual(self.app.chat_id, self.a)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")
        for text in ("ＡＣＭＥ 不存在", "只留在 A 的草稿"):
            query.delete(0, "end")
            query.insert(0, text)
            self.root.update()
            self.assertEqual(rows.size(), 0)
        query.delete(0, "end")
        query.insert(0, " 客户　ａＣＭｅ ")
        self.root.update()
        self.assertEqual(rows.size(), 1)
        rows.selection_set(0)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertEqual(self.paths, [])
        go.invoke()
        self.settle(lambda: self.app.chat_id == target and not self.app.active)
        self.assertFalse(w.winfo_exists())
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(target)) and data is None for path, data in self.paths))

    def test_find_copyable_short_and_full_identifier_without_touching_history(self):
        # Both records share the complete title; the visible rail cue and
        # copied identifier should lead to the intended one without opening it.
        target = self.b
        w, query, rows, go = self.show()
        for text in (target[:8], target.upper(), f"阶段 {target[:8].upper()} BETA"):
            query.delete(0, "end")
            query.insert(0, text)
            self.root.update()
            self.assertEqual(rows.size(), 1)
            self.assertTrue(rows.get(0).startswith(target[:8]))
            self.assertFalse(rows.curselection())
            self.assertTrue(go.instate(["disabled"]))
            self.assertEqual(self.paths, [])
            self.assertEqual(self.app.chat_id, self.a)
        query.delete(0, "end")
        query.insert(0, f"ALPHA {target[:8]}")
        self.root.update()
        self.assertEqual(rows.size(), 0)
        query.delete(0, "end")
        query.insert(0, target)
        self.root.update()
        rows.selection_set(0)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertEqual(self.paths, [])
        self.assertTrue(go.instate(["!disabled"]))
        go.invoke()
        self.settle(lambda: self.app.chat_id == target and not self.app.active)
        self.assertFalse(w.winfo_exists())
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(target)) and data is None
                            for path, data in self.paths))
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "")
        self.app.activate(self.a)
        self.settle(lambda: not self.app.active)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")

    def test_width_equivalent_renamed_selection_still_requires_reselection(self):
        w, query, rows, go = self.show()
        query.insert("end", "ＢＥＴＡ")
        self.root.update()
        self.assertEqual(rows.size(), 2)
        rows.selection_set(0)
        rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        original = next(r for r in self.app.thread_rows if r["title"].endswith("BETA"))
        changed = dict(original, title=original["title"][:-4] + "ＢＥＴＡ")
        self.app.refresh_thread_list([changed if r["id"] == changed["id"] else r for r in self.app.thread_rows])
        go.invoke()
        self.root.update()
        self.assertTrue(w.winfo_exists())
        self.assertEqual(rows.size(), 2)
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        self.assertEqual(self.paths, [])
        self.assertEqual(self.app.chat_id, self.a)


    def test_real_compact_same_name_long_titles_keep_two_readable_rows_and_exact_selected_identity(self):
        title=("跨项目共同超长会话标题供核对"*10)+"唯一末尾词"
        self.assertLessEqual(len(title),160)
        for _ in range(2):
            self.api.request(BASE+"/threads",{"title":title})
        self.app.refresh(True)
        self.settle(lambda:len(self.app.thread_rows)==5 and not self.app.active)
        targets=[r for r in self.app.thread_rows if r["title"]==title]
        self.paths.clear()
        w,query,rows,go=self.show()
        query.insert(0,"唯一末尾词")
        w.geometry("360x235")
        self.root.update()
        self.assertEqual((w.winfo_width(),w.winfo_height()),(360,235))
        self.assertEqual(rows.size(),2)
        self.assertFalse(rows.curselection())
        self.assertTrue(go.instate(["disabled"]))
        rows.selection_set(1);rows.event_generate("<<ListboxSelect>>")
        self.root.update()
        # The exact supported compact geometry previously let a long Label
        # eat the list: height12px, second row bbox=None, and identity clipped.
        self.assertTrue(rows.winfo_viewable())
        for i in (0,1):
            bounds=rows.bbox(i)
            self.assertIsNotNone(bounds,"both same-name choices must remain readable")
            self.assertLessEqual(bounds[1]+bounds[3],rows.winfo_height())
        def walk(parent):
            yield parent
            for child in parent.winfo_children():yield from walk(child)
        detail=next((item for item in walk(w) if item.winfo_class()=="Text"),None)
        self.assertIsNotNone(detail,"the exact selected identity/long title must have a scrollable reader")
        text=detail.get("1.0","end-1c")
        self.assertEqual(detail.cget("state"),"disabled")
        self.assertIn(targets[1]["id"],text)
        self.assertIn(title,text)
        self.assertIn(targets[1]["created_at"][:4],text)
        self.assertNotIn(targets[0]["id"],text)
        for i,row in enumerate(targets):
            self.assertTrue(rows.get(i).startswith(row["id"][:8]),"identifier must be visible before a long caption")
        for width,height in ((360,235),(420,300),(700,440)):
            w.geometry(f"{width}x{height}");self.root.update()
            self.assertEqual((w.winfo_width(),w.winfo_height()),(width,height))
            self.assertTrue(go.winfo_viewable())
            self.assertTrue(detail.winfo_viewable())
            self.assertGreaterEqual(rows.winfo_height(),rows.bbox(1)[1]+rows.bbox(1)[3])
            self.assertLessEqual(detail.winfo_rootx()+detail.winfo_width(),w.winfo_rootx()+w.winfo_width())
            self.assertLessEqual(detail.winfo_rooty()+detail.winfo_height(),w.winfo_rooty()+w.winfo_height())
        w.geometry("360x235");self.root.update()
        self.assertEqual((w.winfo_width(),w.winfo_height()),(360,235))
        self.assertLess(detail.yview()[1],1.0,"the remaining title must be reachable by scrolling")
        # Exercise the actual scrollbar's user drag callback once after
        # resizing, including its wrapped-pixel layout synchronisation.
        detail.tk.call(detail.vbar.cget("command"),"moveto","1.0")
        self.root.update()
        self.assertEqual(detail.yview()[1],1.0)
        self.assertIsNotNone(detail.bbox("end-2c"))
        self.assertIn("唯一末尾词",detail.get(detail.index("@3,3"),"end-1c"))
        self.assertEqual(rows.curselection(),(1,))
        self.assertEqual(self.paths,[])
        self.assertEqual(self.app.chat_id,self.a)
        go.invoke()
        self.settle(lambda:self.app.chat_id==targets[1]["id"] and not self.app.active)
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(targets[1]["id"])) and data is None for path,data in self.paths))
        self.app.activate(self.a);self.settle(lambda:not self.app.active)
        self.assertEqual(self.app.compose.get("1.0","end-1c"),"只留在 A 的草稿")

    def test_queued_selection_before_detail_repaint_never_opens_another_same_name_thread(self):
        w,query,rows,go=self.show()
        query.insert(0,"BETA");self.root.update()
        targets=[r for r in self.app.thread_rows if r["title"].endswith("BETA")]
        self.assertEqual(rows.size(),2)
        rows.selection_set(0);rows.event_generate("<<ListboxSelect>>");self.root.update()
        self.assertTrue(go.instate(["!disabled"]))
        # The native selection may change before its virtual event is
        # delivered; the old already-confirmed identity is not the new row.
        rows.selection_clear(0,"end");rows.selection_set(1)
        go.invoke()
        self.root.update()
        self.assertTrue(w.winfo_exists(),"old visible detail opened another same-name thread")
        self.assertEqual(self.app.chat_id,self.a)
        self.assertEqual(self.paths,[])
        def walk(parent):
            yield parent
            for child in parent.winfo_children():yield from walk(child)
        detail=next(item for item in walk(w) if item.winfo_class()=="Text")
        self.assertIn(targets[1]["id"],detail.get("1.0","end-1c"))
        self.assertNotIn(targets[0]["id"],detail.get("1.0","end-1c"))
        self.assertTrue(any("选择已变化" in item.cget("text")
                            for item in walk(w) if item.winfo_class()=="TLabel"))
        rows.event_generate("<<ListboxSelect>>");self.root.update()
        self.assertEqual(rows.curselection(),(1,))
        self.assertTrue(go.instate(["!disabled"]))
        go.invoke()
        self.settle(lambda:self.app.chat_id==targets[1]["id"] and not self.app.active)
        self.assertTrue(self.paths)
        self.assertTrue(all(path.startswith(thread_path(targets[1]["id"])) and data is None for path,data in self.paths))


    def test_high_dpi_compact_same_name_rows_and_scroll_end_stay_usable(self):
        # Tk's display scaling outlives an individual window on X11. Check
        # a real higher-DPI display with freshly configured native fonts,
        # while restoring both metrics before the owning root is destroyed.
        from tkinter import font
        scaling=float(self.root.tk.call("tk","scaling"))
        faces=[font.nametofont(name,root=self.root) for name in
               ("TkDefaultFont","TkTextFont","TkFixedFont","TkHeadingFont")]
        sizes=[int(face.cget("size")) for face in faces]
        def remeasure():
            for face,size in zip(faces,sizes):
                face.configure(size=size+(1 if size>=0 else -1))
                face.configure(size=size)
        try:
            self.root.tk.call("tk","scaling",2.0)
            remeasure()
            self.assertGreater(float(self.root.tk.call("tk","scaling")),1.9)
            print("high-DPI finder actual line metrics:",faces[0].metrics("linespace"),flush=True)
            self.test_real_compact_same_name_long_titles_keep_two_readable_rows_and_exact_selected_identity()
        finally:
            self.root.tk.call("tk","scaling",scaling)
            remeasure()


    def test_extra_large_fonts_keep_all_finder_controls_and_cancel_readable(self):
        # Oversized accessibility fonts may genuinely require a larger
        # measured minimum. A resize must not cut off the Cancel button,
        # either matching row, the scrollbars or the exact detail reader.
        from tkinter import font
        scaling = float(self.root.tk.call("tk", "scaling"))
        faces = [font.nametofont(name, root=self.root) for name in
                 ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkHeadingFont")]
        sizes = [int(face.cget("size")) for face in faces]

        def remeasure():
            for face, size in zip(faces, sizes):
                face.configure(size=size + (1 if size >= 0 else -1))
                face.configure(size=size)

        try:
            self.root.tk.call("tk", "scaling", 3.0)
            remeasure()
            self.assertGreater(float(self.root.tk.call("tk", "scaling")), 2.9)
            w, query, rows, go = self.show()
            query.insert(0, "BETA")
            self.root.update()
            def walk(parent):
                yield parent
                for child in parent.winfo_children():
                    yield from walk(child)
            controls = list(walk(w))
            cancel = next(item for item in controls if item.winfo_class() == "TButton" and item.cget("text") == "取消")
            hint = next(item for item in controls if item.winfo_class() == "TLabel")
            detail = next(item for item in controls if item.winfo_class() == "Text")
            bars = [item for item in controls if item.winfo_class() in ("TScrollbar", "Scrollbar")]
            expected = [row for row in self.app.thread_rows if row["title"].endswith("BETA")]
            self.assertEqual(rows.size(), 2)
            self.assertTrue(go.instate(["disabled"]))
            rows.selection_set(1)
            rows.event_generate("<<ListboxSelect>>")
            self.root.update()
            selected_text = detail.get("1.0", "end-1c")
            self.assertIn(expected[1]["id"], selected_text)
            self.assertNotIn(expected[0]["id"], selected_text)
            for width, height in ((360, 235), (700, 440), (360, 235)):
                w.geometry(f"{width}x{height}")
                self.root.update()
                self.assertGreaterEqual(w.winfo_width(), width)
                self.assertGreaterEqual(w.winfo_height(), height)
                self.assertGreaterEqual(w.winfo_height(), w.minsize()[1])
                self.assertEqual(rows.curselection(), (1,))
                self.assertEqual(detail.get("1.0", "end-1c"), selected_text)
                self.assertTrue(go.instate(["!disabled"]))
                for widget in (hint, query, rows, detail, go, cancel, *bars):
                    self.assertTrue(widget.winfo_viewable())
                    self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                         w.winfo_rootx() + w.winfo_width())
                    self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                         w.winfo_rooty() + w.winfo_height())
                for widget in (hint, query, detail, go, cancel, *bars):
                    self.assertGreaterEqual(widget.winfo_height(), widget.winfo_reqheight())
                for widget in (go, cancel, *bars):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                for index in (0, 1):
                    bounds = rows.bbox(index)
                    self.assertIsNotNone(bounds)
                    self.assertLessEqual(bounds[1] + bounds[3], rows.winfo_height())
            detail.tk.call(detail.vbar.cget("command"), "moveto", "1.0")
            self.root.update()
            self.assertEqual(detail.yview()[1], 1.0)
            self.assertIsNotNone(detail.bbox("end-2c"))
            cancel.invoke()
            self.settle(lambda: not w.winfo_exists())
            self.assertEqual(self.app.chat_id, self.a)
            self.assertEqual(self.app.compose.get("1.0", "end-1c"), "只留在 A 的草稿")
            self.assertEqual(self.paths, [])
        finally:
            self.root.tk.call("tk", "scaling", scaling)
            remeasure()


    def test_main_same_name_selected_title_reader_remains_exact_and_keyboard_readable(self):
        # The normal sidebar must identify similar long rows without forcing
        # a separate search dialog, at both supported window sizes and native
        # high-DPI font metrics. Keep the shared chat_title scope untouched.
        from tkinter import font
        from assistant_desktop import brief
        scaling = float(self.root.tk.call("tk", "scaling"))
        faces = [font.nametofont(name, root=self.root) for name in
                 ("TkDefaultFont", "TkTextFont", "TkFixedFont", "TkHeadingFont")]
        sizes = [int(face.cget("size")) for face in faces]

        def remeasure():
            for face, size in zip(faces, sizes):
                face.configure(size=size+(1 if size >= 0 else -1))
                face.configure(size=size)

        try:
            self.root.tk.call("tk", "scaling", 2.0)
            remeasure()
            self.assertGreater(float(self.root.tk.call("tk", "scaling")), 1.9)
            title = "同一个长期合成事项的完整标题" * 8 + "唯一末尾词"
            a, b = [self.api.request(BASE + "/threads", {"title": title})["id"] for _ in range(2)]
            self.app.refresh(True)
            self.settle(lambda: len(self.app.thread_rows) == 5 and not self.app.active)
            self.app.activate(a)
            self.settle(lambda: self.app.chat_id == a and not self.app.active)
            actual = self.app.threads
            choices = {row["id"]: i for i, row in enumerate(self.app.thread_rows)}
            for identifier in (a, b):
                self.assertTrue(actual.get(choices[identifier]).startswith(identifier[:8]),
                                "same-name rows need their visible identity before the clipped title")
            self.assertNotEqual(actual.get(choices[a]), actual.get(choices[b]))
            self.assertEqual(self.app.chat_title.get(), brief(title))
            reader = self.app._current_thread_reader
            self.assertTrue(reader.instate(["readonly"]))
            self.assertEqual(reader.get(), f"{a[:8]} · {title} · 编号 {a}")
            self.app.compose.insert("1.0", "A 的独立未发草稿")
            self.paths.clear()

            for width, height in ((700, 500), (990, 710), (700, 500)):
                self.root.geometry(f"{width}x{height}")
                self.root.update()
                self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (width, height))
                self.assertTrue(reader.winfo_viewable())
                self.assertTrue(actual.winfo_viewable())
                for widget in (reader, actual, self.app.send_button):
                    self.assertLessEqual(widget.winfo_rootx()+widget.winfo_width(),
                                         self.root.winfo_rootx()+width)
                    self.assertLessEqual(widget.winfo_rooty()+widget.winfo_height(),
                                         self.root.winfo_rooty()+height)
                actual.yview(0)
                self.root.update_idletasks()
                self.assertIsNotNone(actual.bbox(0))
                self.assertIsNotNone(actual.bbox(1))
                self.assertGreaterEqual(actual.winfo_height(), actual.bbox(1)[1]+actual.bbox(1)[3])
                cue_pixels = int(self.root.tk.call("font", "measure", actual.cget("font"), a[:8]+" · "))
                self.assertLess(cue_pixels, actual.winfo_width()-4)
                reader.focus_force()
                self.root.update()
                reader.event_generate("<End>")
                self.root.update()
                self.assertEqual(reader.xview()[1], 1.0, "complete title and original ID must be reachable")
                self.assertGreater(reader.xview()[0], 0.0)
                # A passive repaint must not pull the reader away from the
                # tail that the owner explicitly scrolled to inspect.
                self.app.refresh_thread_list(self.app.thread_rows)
                self.root.update()
                self.assertEqual(reader.xview()[1], 1.0)
                self.assertIs(self.root.focus_get(), reader)
                reader.event_generate("<Home>")
                self.root.update()
                self.assertEqual(reader.xview()[0], 0.0)
                reader.event_generate("<KeyPress>", keysym="x")
                self.root.update()
                self.assertEqual(reader.get(), f"{a[:8]} · {title} · 编号 {a}")
                next_widget = reader.tk_focusNext()
                reader.event_generate("<Tab>")
                self.root.update()
                self.assertIs(self.root.focus_get(), next_widget)
            self.assertEqual(self.paths, [], "reading the exact caption must not request history or send")
            self.assertEqual(self.app.compose.get("1.0", "end-1c"), "A 的独立未发草稿")

            # Physical list selection must open just the intended same-name
            # record. Its complete reader and unsent draft remain separate.
            actual.see(choices[b])
            self.root.update_idletasks()
            _, y, _, h = actual.bbox(choices[b])
            actual.event_generate("<ButtonPress-1>", x=8, y=y+h//2)
            actual.event_generate("<ButtonRelease-1>", x=8, y=y+h//2)
            self.settle(lambda: self.app.chat_id == b and not self.app.active)
            self.assertEqual(reader.get(), f"{b[:8]} · {title} · 编号 {b}")
            self.assertEqual(reader.xview()[0], 0.0)
            self.assertEqual(self.app.compose.get("1.0", "end-1c"), "")
            self.assertTrue(self.paths)
            self.assertTrue(all(path.startswith(thread_path(b)) and data is None
                                for path, data in self.paths))
            self.paths.clear()
            self.app.new_draft_button.invoke()
            self.root.update()
            self.assertIsNone(self.app.chat_id)
            self.assertIn("未绑定", reader.get())
            self.assertNotIn(b, reader.get())
            self.assertEqual(self.paths, [])
        finally:
            self.root.tk.call("tk", "scaling", scaling)
            remeasure()
