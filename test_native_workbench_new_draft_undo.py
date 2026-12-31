"""A settled task is not an undoable edit in the next workbench draft."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "requires actual Linux Tk")
class WorkbenchDraftUndo(unittest.TestCase):
    def test_settled_task_cannot_be_undone_into_new_form(self):
        first = "甲任务：核对日期\n保留原件编号 A-01"
        second = "乙任务：核对数量\n保留原件编号 B-02"
        state, posts = {}, []
        request = LocalAPI.request
        driver = native.OrdinaryMemoryNative()
        def observe(api, path, data=None, **kwargs):
            if api is state.get("api") and data is not None:
                posts.append((path, dict(data)))
            return request(api, path, data, **kwargs)
        def key(widget, stroke):
            widget.event_generate(stroke)
            widget.update()
        def paste(widget, text):
            widget.clipboard_clear()
            widget.clipboard_append(text)
            widget.event_generate("<<Paste>>")
            widget.update()
        with TemporaryDirectory() as temp:
            db = Path(temp) / "fixture.sqlite"
            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    app.root.tk.call("tk", "scaling", 1.75)
                    driver.click(app.root, "多文件工作台")
                    app.files_window.geometry("700x500")
                    state["step"] = "open"
                    return False
                view = app.files_view
                if view.busy or not view.win.winfo_viewable():
                    return False
                editor = view.prompt
                read = lambda: editor.get("1.0", "end-1c")
                if state["step"] == "open":
                    state["api"] = view.api
                    self.assertEqual((view.win.winfo_width(), view.win.winfo_height()), (700, 500))
                    editor.focus_force()
                    paste(editor, first)
                    view.count.insert(0, "2")
                    self.assertEqual(read(), first)
                    view.new_btn.focus_force()
                    key(view.new_btn, "<KeyPress-space>")
                    state["step"] = "settled"
                    return False
                self.assertEqual(posts, [("/api/tasks", {"instruction": first, "expected": 2})])
                task, = view.items
                self.assertEqual(view.selected, task)
                self.assertEqual((read(), view.count.get()), ("", ""))
                editor.focus_force()
                editor.update()
                key(editor, "<Control-z>")
                self.assertEqual(read(), "", "Undo in a fresh form restored the previous submitted task")
                paste(editor, second)
                self.assertEqual(read(), second)
                key(editor, "<Control-z>")
                self.assertEqual(read(), "")
                key(editor, "<Control-z>")
                self.assertEqual(read(), "")
                editor.event_generate("<<Redo>>")
                editor.update()
                self.assertEqual(read(), second)
                self.assertEqual((view.selected, view.count.get()), (task, ""))
                self.assertEqual(posts, [("/api/tasks", {"instruction": first, "expected": 2})])
                with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                    self.assertEqual(conn.execute(
                        "select b.id,b.instruction,b.expected from batches b join workbench_tasks t on t.id=b.id"
                    ).fetchall(), [(task, first, 2)])
                return True
            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("no inference")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
