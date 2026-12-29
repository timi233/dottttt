"""Keep a browsed section of task history in view during a read-only refresh."""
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
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real Linux Tk required")
class WorkbenchListPosition(unittest.TestCase):
    def test_refresh_keeps_browsed_rows_without_switching_the_open_receipt(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            state, wire = {}, []
            request = LocalAPI.request
            driver = native.OrdinaryMemoryNative()

            def observe(client, path, data=None, **options):
                if client is state.get("view_api"):
                    wire.append((path, data is not None))
                return request(client, path, data, **options)

            def stored():
                with closing(sqlite3.connect(db)) as conn:
                    return conn.execute("SELECT id, outcome, result FROM workbench_tasks ORDER BY id").fetchall()

            def top(tree):
                return next((tree.identify_row(y) for y in range(1, 45) if tree.identify_row(y)), None)

            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    ctl = LocalAPI(app.api.port)
                    state["control"] = ctl
                    for _ in range(35):
                        ctl.create("整理每周材料", 1)
                    complete = ctl.create("整理每周材料", 1)["batch_id"]
                    sample = Path(tmp) / "receipt.txt"
                    sample.write_text("合成档案第一行\n本地归档复核", encoding="utf-8")
                    ctl.upload(complete, sample)
                    self.assertEqual(wait_complete(ctl, complete)["state"], "complete")
                    state["complete"] = complete
                    driver.click(app.root, "多文件工作台 ↗")
                    app.files_window.geometry("700x500")
                    state["stage"] = "open"
                    return False
                view = app.files_view
                if view.busy or len(view.items) < 36:
                    return False
                tree, win = view.tree, view.win
                if state["stage"] == "open":
                    tree.selection_set(state["complete"])
                    tree.focus(state["complete"])
                    tree.see(state["complete"])
                    win.update()
                    view.prompt.insert("1.0", "未提交的工作台草稿")
                    self.assertEqual(view.selected, state["complete"])
                    state["receipt"] = view.output.get("1.0", "end-1c")
                    self.assertIn("本地归档复核", state["receipt"])
                    tree.yview_moveto(.64)
                    win.update_idletasks()
                    self.assertFalse(tree.bbox(state["complete"]))
                    anchor = top(tree)
                    self.assertTrue(anchor)
                    state["top"] = anchor
                    # A second ordinary local client adds a same-title waiting
                    # task ahead of the visible portion while the receipt is open.
                    state["other"] = state["control"].create("整理每周材料", 1)["batch_id"]
                    state["db_before"] = stored()
                    state["view_api"] = view.api
                    view.refresh_btn.invoke()
                    state["stage"] = "refresh"
                    return False
                self.assertIn(state["other"], view.items)
                self.assertEqual(top(tree), state["top"], "passive refresh pulled history back to the selected receipt")
                self.assertFalse(tree.bbox(state["complete"]))
                self.assertEqual((view.selected, tree.selection(), tree.focus()),
                                 (state["complete"], (state["complete"],), state["complete"]))
                self.assertEqual(view.output.get("1.0", "end-1c"), state["receipt"])
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "未提交的工作台草稿")
                self.assertEqual(wire, [("/api/config", False), ("/api/tasks", False)])
                self.assertEqual(stored(), state["db_before"])
                # A deliberate find, unlike a refresh, still reveals its target.
                view.find_entry.insert(0, state["complete"])
                view.find_next.invoke()
                win.update()
                self.assertTrue(tree.bbox(state["complete"]))
                self.assertEqual(tree.selection(), (state["complete"],))
                self.assertEqual(wire, [("/api/config", False), ("/api/tasks", False)])
                return True

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("no model for offline fixture")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
