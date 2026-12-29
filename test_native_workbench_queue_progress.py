"""Use already loaded receipt counts to find a partially filled native batch."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from tkinter.ttk import Style
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "real Linux Tk required")
class WorkbenchQueueProgress(unittest.TestCase):
    def test_same_title_partial_and_manual_batches_findable_without_read_or_start(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "queue.sqlite"
            driver = native.OrdinaryMemoryNative()
            ids, state, wire = {}, {}, []
            request = LocalAPI.request

            def observe(client, path, data=None, **options):
                if client is state.get("view_api"):
                    wire.append((path, data is not None))
                return request(client, path, data, **options)

            def stored():
                with closing(sqlite3.connect(db)) as conn:
                    return conn.execute("SELECT id, outcome, result FROM workbench_tasks ORDER BY id").fetchall()

            def drive(app):
                if not app.snapshot:
                    return False
                if not ids:
                    ctl = state["ctl"] = LocalAPI(app.api.port)
                    title = "整理同一批交接材料"
                    source = Path(folder) / "交接.txt"
                    source.write_text("仅作本地验收", encoding="utf-8")
                    for name, count in (("empty", 3), ("partial", 3), ("manual", None), ("done", 1)):
                        ids[name] = ctl.create(title, count)["batch_id"]
                        if name != "empty":
                            ctl.upload(ids[name], source)
                    self.assertEqual(wait_complete(ctl, ids["done"])["state"], "complete")
                    driver.click(app.root, "多文件工作台 ↗")
                    app.files_window.geometry("700x500")
                    return False
                view = app.files_view
                if view.busy or set(view.items) != set(ids.values()):
                    return False
                win, tree, finder = view.win, view.tree, view.find_entry
                if state.get("refreshing"):
                    self.assertEqual(view.selected, ids["done"])
                    self.assertEqual(view.output.get("1.0", "end-1c"), state["receipt"])
                    self.assertIn("2/3", tree.item(ids["partial"], "text"))
                    self.assertEqual(view._find_matches, ())
                    finder.delete(0, "end")
                    finder.insert(0, "2/3")
                    self.assertEqual(view._find_matches, (ids["partial"],))
                    self.assertEqual(view.prompt.get("1.0", "end-1c"), "未发送草稿")
                    self.assertEqual(wire, [("/api/config", False), ("/api/tasks", False)])
                    return True
                tree.selection_set(ids["done"])
                tree.focus(ids["done"])
                win.update()
                self.assertEqual(view.selected, ids["done"])
                state["view_api"] = view.api
                before = stored()
                view.prompt.insert("1.0", "未发送草稿")
                receipt = view.output.get("1.0", "end-1c")
                self.assertIn("仅作本地验收", receipt)
                for name, cue in (("empty", "0/3"), ("partial", "1/3"), ("manual", "已收1份")):
                    label = tree.item(ids[name], "text")
                    self.assertIn(cue, label, f"{name} row hides received-file count")
                    self.assertIn("#" + ids[name][-8:], label)
                    box = tree.bbox(ids[name], "#0")
                    self.assertTrue(box)
                    x, y, width, height = box
                    start = next((px for px in range(x, x + width)
                                  if tree.identify_element(px, y + height // 2).endswith("text")), None)
                    self.assertIsNotNone(start)
                    font = Style(win).lookup("Treeview", "font") or "TkDefaultFont"
                    needed = tree.tk.call("font", "measure", font, label[:label.index(cue) + len(cue)])
                    self.assertLessEqual(start + needed, min(tree.winfo_width(), x + width),
                                         f"{name} progress cue is clipped in the live queue")
                finder.focus_force()
                for text, target in (("１／３ 收件中", "partial"), ("已收1份", "manual"), ("0/3", "empty")):
                    previous = view.selected
                    finder.delete(0, "end")
                    finder.insert(0, text)
                    win.update()
                    self.assertEqual(view.selected, previous)
                    self.assertEqual(view._find_matches, (ids[target],))
                    finder.event_generate("<Return>")
                    win.update()
                    self.assertEqual((view.selected, tree.selection(), tree.focus()),
                                     (ids[target], (ids[target],), ids[target]))
                    self.assertIn("已收：", view.output.get("1.0", "end-1c"))
                    self.assertEqual(view.start_btn.instate(["!disabled"]), target == "manual")
                tree.selection_set(ids["done"])
                win.update()
                self.assertEqual(view.output.get("1.0", "end-1c"), receipt)
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "未发送草稿")
                self.assertEqual(wire, [])
                self.assertEqual(stored(), before)
                finder.delete(0, "end")
                finder.insert(0, "1/3")
                state["receipt"] = receipt
                # One explicit upload by a second local client; the viewer
                # must not send, replay or read the original when it refreshes.
                new = Path(folder) / "补充.txt"
                new.write_text("另一份合成附件", encoding="utf-8")
                state["ctl"].upload(ids["partial"], new)
                state["refreshing"] = True
                view.refresh_btn.invoke()
                return False

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("no model in this fixture")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
