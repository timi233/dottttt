"""A long source preview must select from the line the reader sees."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native Linux Tk required")
class OriginalKeyboardAnchor(unittest.TestCase):
    def test_read_from_first_visible_original_character(self):
        self.check_reader(jump=False)

    def test_read_from_explicitly_located_original_line(self):
        self.check_reader(jump=True)

    def test_invalid_locator_keeps_last_verified_passage_until_correction(self):
        self.check_reader(jump=True, invalid=True)

    def check_reader(self, *, jump, invalid=False):
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        def walk(w):
            for child in w.winfo_children():
                yield child
                yield from walk(child)

        with TemporaryDirectory() as tmp:
            driver = native.OrdinaryMemoryNative()
            db = Path(tmp).resolve() / "synthetic.sqlite"
            stages, tasks, calls = [], [], []
            owner = {}
            original = LocalAPI.request

            def log(api, path, data=None, **kw):
                if api is owner.get("view"):
                    calls.append((path, data, kw.get("source_preview", False)))
                return original(api, path, data, **kw)

            def drive(app):
                if not app.snapshot or app.active:
                    return False
                if not stages:
                    owner["chat"] = app.api.request(BASE + "/threads", {"title": "回到原会话"})["id"]
                    app.refresh(explicit=True)
                    stages.append("chat")
                    return False
                if stages[-1] == "chat":
                    if app.chat_id != owner["chat"]:
                        app.activate(owner["chat"])
                        return False
                    app.compose.insert("1.0", "只保留草稿，不发送")
                    api = LocalAPI(app.api.port)
                    for label in "甲乙":
                        task = api.create("同名任务", 1)["batch_id"]
                        f = db.parent / label / "同名.txt"
                        f.parent.mkdir()
                        body = "\n".join(f"{label}原文第{i}行" for i in range(1, 86))
                        f.write_text(body, encoding="utf-8")
                        api.upload(task, f)
                        self.assertEqual(wait_complete(api, task)["state"], "complete")
                        tasks.append((task, label, body))
                    driver.click(app.root, "多文件工作台 ↗")
                    stages.append("open")
                    return False
                view = app.files_view
                if view.busy or len(view.items) != 2 or not view.win.winfo_viewable():
                    return False
                if stages[-1] == "open":
                    owner["view"] = view.api
                    owner["target"] = next(record for record in tasks if record[0] != view.selected)
                    view.tree.selection_set(owner["target"][0])
                    stages.append("select")
                    return False
                task, label, body = owner["target"]
                if view.selected != task:
                    return False
                if stages[-1] == "select":
                    if not view.source_btn.winfo_viewable() or view.source_btn.instate(["disabled"]):
                        return False
                    self.assertEqual(view.tree.selection(), (task,))
                    self.assertEqual(calls, [])
                    view.source_btn.invoke()
                    stages.append("read")
                    return False
                windows = [w for w in view.win.winfo_children() if w.winfo_class() == "Toplevel"]
                if len(windows) != 1 or not windows[0].winfo_viewable():
                    return False
                win, = windows
                children = list(walk(win))
                reader, = (w for w in children if isinstance(w, ScrolledText))
                entry, = (w for w in children if isinstance(w, ttk.Entry))
                self.assertEqual(reader.get("1.0", "end-1c"), body)
                self.assertEqual(reader.cget("state"), "disabled")
                def focus_for_keys(widget):
                    # The isolated X11 display has no window manager. A
                    # newly mapped transient may not yet own keyboard focus;
                    # settle real focus events before synthesizing keystrokes.
                    widget.focus_force()
                    win.update()
                    self.assertIs(win.focus_get(), widget, "keyboard event target did not receive focus")

                def keyboard_select(row):
                    focus_for_keys(reader)
                    reader.event_generate("<Shift-Right>")
                    win.update_idletasks()
                    self.assertEqual(tuple(map(str, reader.tag_ranges("sel"))),
                                     (f"{row}.0", f"{row}.1"), "keyboard selected somewhere other than the visible line")
                    self.assertIsNotNone(reader.dlineinfo(f"{row}.0"))
                    self.assertEqual(reader.get("sel.first","sel.last"), label)
                if not jump:
                    keyboard_select(1)
                else:
                    # Simulate moving to the end first. Locating a different row
                    # must replace the former selection and keyboard starting point.
                    focus_for_keys(reader)
                    reader.event_generate("<Control-End>")
                    reader.event_generate("<Shift-Left>")
                    entry.delete(0, "end")
                    entry.insert(0, "49")
                    focus_for_keys(entry)
                    entry.event_generate("<Return>")
                    win.update_idletasks()
                    self.assertEqual(reader.get(*reader.tag_ranges("source_line")), label + "原文第49行")
                    keyboard_select(49)
                    if invalid:
                        # A failed new lookup must not erase the visible mark on
                        # the last located passage or silently select a different one.
                        last_view = reader.yview()
                        for entered, diagnostic in (("4x", "请输入有效的原文行号。"),
                                                    ("86", "原文只有 85 行。")):
                            focus_for_keys(entry)
                            entry.delete(0, "end")
                            entry.insert(0, entered)
                            entry.event_generate("<Return>")
                            win.update_idletasks()
                            labels = [w for w in children if isinstance(w, ttk.Label)
                                      and w.cget("textvariable")]
                            self.assertIn(diagnostic, [str(win.getvar(w.cget("textvariable"))) for w in labels])
                            self.assertEqual(tuple(map(str, reader.tag_ranges("source_line"))),
                                             ("49.0", str(reader.index("49.end"))),
                                             "invalid locator erased the verified passage")
                            self.assertIs(win.focus_get(), entry)
                            self.assertEqual(entry.get(), entered)
                            self.assertEqual(reader.yview(), last_view)
                        entry.delete(0, "end")
                        entry.insert(0, "61")
                        entry.event_generate("<Return>")
                        win.update_idletasks()
                        self.assertEqual(reader.get(*reader.tag_ranges("source_line")), label + "原文第61行")
                        self.assertEqual(str(reader.index("insert")), "61.0")
                focus_for_keys(reader)
                reader.event_generate("<Escape>")
                self.assertFalse(win.winfo_exists())
                view.win.tk.call(view.win.protocol("WM_DELETE_WINDOW"))
                self.assertEqual(app.chat_id, owner["chat"])
                self.assertEqual(app.compose.get("1.0", "end-1c"), "只保留草稿，不发送")
                self.assertEqual(calls, [(view.api.path(task)+"/sources/0", {}, True)])
                return True

            try:
                with patch.object(LocalAPI, "request", log), patch("server.ask_model",
                        side_effect=AssertionError("offline only")) as model:
                    driver.run_app(db, drive, discard_verified_text=True)
                    model.assert_not_called()
            finally:
                owner.clear()
                gc.collect()
