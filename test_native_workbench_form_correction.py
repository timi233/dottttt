"""Keyboard-only correction of a rejected workbench form never posts a partial task."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk required")
class WorkbenchCorrection(unittest.TestCase):
    def test_invalid_count_returns_to_exact_field_before_one_deliberate_submit(self):
        self._correct(False)

    def test_long_instruction_returns_to_editor_without_clipping_or_posting(self):
        self._correct(True)

    def _correct(self, long):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite"
            driver = native.OrdinaryMemoryNative()
            state, posts = {}, []
            request = LocalAPI.request
            def observe(api, path, data=None, **kwargs):
                if api is state.get("api") and data is not None:
                    posts.append((path, dict(data)))
                return request(api, path, data, **kwargs)
            def key(widget, stroke):
                widget.event_generate(stroke)
                widget.update()
            def activate(view):
                view.new_btn.focus_force()
                view.win.update()
                key(view.new_btn, "<KeyPress-space>")
            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    driver.click(app.root, "多文件工作台 ↗")
                    app.files_window.geometry("650x500")
                    state["stage"] = "open"
                    return False
                view = app.files_view
                if view.busy or not view.win.winfo_viewable():
                    return False
                if state["stage"] == "open":
                    state["api"] = view.api
                    prompt = "甲" * 8190 + "\n𠮷尾" if long else "合成核对\n保留原字段"
                    view.prompt.insert("1.0", prompt)
                    view.count.insert(0, "2" if long else "33")
                    activate(view)
                    self.assertEqual(posts, [])
                    self.assertEqual(view.prompt.get("1.0", "end-1c"), prompt)
                    if long:
                        self.assertIn("超出 1 字", view.status.get())
                        self.assertIs(view.win.focus_get(), view.prompt)
                        self.assertEqual(view.count.get(), "2")
                        key(view.prompt, "<Control-End>")
                        key(view.prompt, "<BackSpace>")
                        prompt = prompt[:-1]
                        self.assertEqual(len(prompt), 8192)
                    else:
                        self.assertIs(view.win.focus_get(), view.count)
                        self.assertEqual(view.count.selection_present(), True)
                        self.assertEqual(view.count.get(), "33")
                        key(view.count, "<KeyPress-2>")
                    self.assertEqual(view.count.get(), "2")
                    self.assertEqual(view.prompt.get("1.0", "end-1c"), prompt)
                    self.assertEqual(posts, [], "correction alone cannot submit")
                    state.update(stage="submitted", expected=prompt)
                    activate(view)
                    return False
                self.assertEqual(posts, [("/api/tasks", {"instruction": state["expected"], "expected": 2})])
                self.assertEqual(len(view.items), 1)
                row, = view.items.values()
                self.assertEqual((row["instruction"], row["expected"], row["state"]),
                                 (state["expected"], 2, "collecting"))
                with closing(sqlite3.connect(db)) as conn:
                    self.assertEqual(conn.execute("select count(*) from workbench_tasks").fetchone()[0], 1)
                return True
            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("no inference")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
