"""Ordinary native chat: title-only local discovery, deliberate exact thread opening."""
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

    def test_search_cancel_and_open_one_of_two_same_title_threads(self):
        self.assertEqual(len(set(self.app.threads.get(0, "end"))), 1)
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
