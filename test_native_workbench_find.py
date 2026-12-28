"""Navigate the already loaded native Workbench tasks, using its real local service."""
import gc
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native display and isolated loopback")
class TaskFinder(unittest.TestCase):
    def test_long_same_title_keyboard_and_local_only_search(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "only-synthetic.sqlite"
            driver = native.OrdinaryMemoryNative()
            prefix = "待核对的合成资料" * 5
            labels = [prefix + " ＢＥＴＡ｜归档", prefix + " ＢＥＴＡ｜归档", prefix + " Alpha｜计划"]
            state, requests = {}, []
            request = LocalAPI.request

            def observe(client, path, data=None, **kwargs):
                if client is state.get("view_client"):
                    requests.append((path, data is not None))
                return request(client, path, data, **kwargs)

            def drive(app):
                if not app.snapshot:
                    return False
                if "ids" not in state:
                    control = LocalAPI(app.api.port)
                    state["ids"] = [control.create(title, 1)["batch_id"] for title in labels]
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                view = app.files_view
                if view.busy or len(view.items) != 3:
                    return False
                state["view_client"] = view.api
                window = view.win
                window.geometry("650x520")
                window.update_idletasks()
                first, second, other = state["ids"]
                captions = [view.tree.item(i, "text") for i in state["ids"]]
                self.assertEqual(len(set(captions)), 3,
                                 "real Workbench renders indistinguishable same-title / long-prefix rows")
                self.assertTrue(all(c.startswith("#" + i[-8:]) for i, c in zip(state["ids"], captions)))
                origin = view.selected
                view.prompt.insert("1.0", "私人草稿，仅留在界面")
                view.tree.focus_force()
                window.update()
                view.tree.event_generate("<Control-f>")
                window.update()
                finder = window.focus_get()
                self.assertIsNotNone(finder)
                self.assertEqual(finder.winfo_class(), "TEntry")
                self.assertEqual(finder, view.find_entry)
                for widget in (finder, view.find_next):
                    self.assertTrue(widget.winfo_viewable())
                    self.assertGreater(widget.winfo_width(), 20)
                    self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                                         window.winfo_rootx() + window.winfo_width())
                detail = view.output.get("1.0", "end-1c")

                def search(text):
                    finder.delete(0, "end")
                    finder.insert(0, text)
                    window.update()

                def key(stroke):
                    finder.event_generate(stroke)
                    window.update()

                search("找不到这条")
                key("<Return>")
                self.assertEqual(view.selected, origin)
                self.assertIn("0", view.find_status.get())
                self.assertEqual(view.output.get("1.0", "end-1c"), detail)
                self.assertTrue(view.find_next.instate(["disabled"]))
                search("归档 bEtA 收件")
                self.assertIn("2", view.find_status.get())
                self.assertEqual(view.selected, origin, "typing must not change the open task")
                order = [i for i in view.items if i in (first, second)]
                start = order[(order.index(origin) + 1) % 2] if origin in order else order[0]
                key("<Return>")
                self.assertEqual(view.selected, start)
                key("<Down>")
                self.assertEqual(view.selected, next(i for i in order if i != start))
                key("<Up>")
                self.assertEqual(view.selected, start)
                self.assertEqual(window.focus_get(), finder)
                search("#" + first[-8:])
                key("<Return>")
                self.assertEqual(view.tree.selection(), (first,))
                self.assertEqual(view.tree.focus(), first, "native arrow keys start on the actual opened row")
                self.assertIn(labels[0], view.output.get("1.0", "end-1c"))
                key("<Escape>")
                self.assertEqual(finder.get(), "")
                self.assertEqual(view.selected, first)
                self.assertEqual(set(view.tree.get_children()), {first, second, other})
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "私人草稿，仅留在界面")
                self.assertEqual(requests, [], "lookup/navigation must not fetch rows or write anything")
                with closing(sqlite3.connect(db)) as sql:
                    self.assertEqual(sql.execute("select count(*) from workbench_tasks").fetchone()[0], 3)
                return True

            try:
                with patch.object(LocalAPI, "request", observe), patch("server.ask_model", side_effect=AssertionError("offline")):
                    driver.run_app(db, drive)
            finally:
                state.clear()
                gc.collect()
