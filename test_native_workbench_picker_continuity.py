"""A desktop multi-file choice owns its target across the picker's nested event loop."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk required")
class WorkbenchPickerContinuity(unittest.TestCase):
    def test_revisit_during_multiselect_cannot_drop_the_returned_files(self):
        self.exercise(change=None)

    def test_a_new_visible_same_title_task_cannot_receive_or_redirect_an_old_pick(self):
        self.exercise(change="other")

    def test_switching_back_to_the_original_row_does_not_rearm_the_old_pick(self):
        self.exercise(change="back")

    def exercise(self, *, change):
        import tkinter as tk
        with TemporaryDirectory() as folder:
            db = Path(folder) / "workbench.sqlite"
            driver = native.OrdinaryMemoryNative()
            files = [Path(folder) / name for name in ("交接甲.txt", "交接乙.txt")]
            for i, file in enumerate(files):
                file.write_text(f"合成记录：{i}", encoding="utf-8")
            state, wire, prepared = {}, [], []
            prepare = LocalAPI._prepare_upload

            def prepare_upload(batch, path):
                prepared.append((batch, Path(path).name))
                return prepare(batch, path)
            original = LocalAPI.request

            def observe(api, path, data=None, **kwargs):
                if api is state.get("api"):
                    wire.append((path, data is not None, data.get("filename") if data is not None else None))
                return original(api, path, data, **kwargs)

            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    ctl = LocalAPI(app.api.port)
                    a, b = [ctl.create("同名交接任务", 3)["batch_id"] for _ in range(2)]
                    state.update(ctl=ctl, a=a, b=b, stage="prepare")
                    driver.click(app.root, "多文件工作台 ↗")
                    return False
                view = app.files_view
                if view.busy or set(view.items) != {state["a"], state["b"]}:
                    return False
                a, b, ctl = state["a"], state["b"], state["ctl"]
                if state["stage"] == "prepare":
                    view.tree.selection_set(a)
                    view.win.update()
                    self.assertEqual(view.selected, a)
                    view.prompt.insert("1.0", "另一个未提交的任务草稿")
                    state["api"] = view.api

                    def choose(**_):
                        # Substitute only the OS dialog's return value. Let Tk
                        # actually dispatch normal window/selection callbacks
                        # while the call is waiting, as a native picker does.
                        returned = tk.BooleanVar(master=view.win)
                        def while_open():
                            if change:
                                view.tree.selection_set(b)
                                if change == "back":
                                    view.win.after_idle(lambda: view.tree.selection_set(a))
                            else:
                                # A real workbench remap during a nested picker
                                # schedules the ordinary two-GET refresh.
                                view.win.withdraw()
                                view.win.deiconify()
                            view.win.after_idle(lambda: returned.set(True))
                        view.win.after_idle(while_open)
                        view.win.wait_variable(returned)
                        return tuple(str(file) for file in files)

                    state["stage"] = "check"
                    with patch("tkinter.filedialog.askopenfilenames", side_effect=choose):
                        view.add_btn.invoke()
                    return False
                if getattr(view, "_revisit_pending", False):
                    return False
                posts = [(p, name) for p, post, name in wire if post]
                if change:
                    self.assertEqual(posts, [], "never post to either same-title task after focus moved")
                    self.assertEqual(wire, [])
                    self.assertEqual(prepared, [], "stale choice must not open either original")
                    self.assertEqual(view.selected, a if change == "back" else b)
                    self.assertIn("未添加", view.status.get())
                else:
                    self.assertEqual(posts, [(f"/api/tasks/{a}/files", f.name) for f in files],
                                     "returned multiselect was dropped during the competing refresh")
                    self.assertEqual(view.selected, a)
                    self.assertEqual(prepared, [(a, f.name) for f in files])
                    self.assertEqual([p for p, _, _ in wire if p in ("/api/tasks", "/api/config")],
                                     ["/api/config", "/api/tasks"], "coalesce the revisit, do not lose it")
                self.assertEqual([f["filename"] for f in ctl.task(a)["files"]],
                                 [] if change else [f.name for f in files])
                self.assertEqual(ctl.task(b)["files"], [])
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "另一个未提交的任务草稿")
                return True

            try:
                with patch.object(LocalAPI, "_prepare_upload", staticmethod(prepare_upload)), \
                        patch.object(LocalAPI, "request", observe), patch("server.ask_model",
                        side_effect=AssertionError("no model")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                state.clear()
                gc.collect()
