"""An unfinished original-file read/save belongs to the Workbench visit that started it."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from evidence.office.xlsx_fixture import synthetic_workbook
from test_word_check_reuse import wait_complete


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk required")
class OriginalRevisit(unittest.TestCase):
    def test_old_original_does_not_open_while_workbench_is_closed(self):
        self.exercise(book=False, reopen_before=False)

    def test_same_task_reopen_does_not_rearm_old_original(self):
        self.exercise(book=False, reopen_before=True)

    def test_same_task_reopen_does_not_publish_old_excel_save(self):
        self.exercise(book=True, reopen_before=True)

    def exercise(self, *, book, reopen_before):
        from tkinter.scrolledtext import ScrolledText

        def children(w):
            for child in w.winfo_children():
                yield child
                yield from children(child)

        with TemporaryDirectory() as directory:
            base = Path(directory)
            db = base / "synthetic.sqlite"
            original = base / ("原始表格.xlsx" if book else "原始记录.txt")
            raw = synthetic_workbook() if book else "仅在本次打开时显示的合成原文。".encode()
            original.write_bytes(raw)
            named = base / "已明确选择的副本.xlsx"
            driver = native.OrdinaryMemoryNative()
            held, release = Event(), Event()
            api_method = "download_workbook" if book else "preview_source"
            real = getattr(LocalAPI, api_method)
            recorded, state = [], {}

            def read(client, task, index, *args):
                result = real(client, task, index, *args)
                if client is state.get("client"):
                    recorded.append((task, index))
                    if len(recorded) == 1:
                        held.set()
                        if not release.wait(6):
                            raise AssertionError("real checked loopback response remained held")
                return result

            def drive(app):
                if not app.snapshot:
                    return False
                if not state:
                    api = LocalAPI(app.api.port)
                    task = api.create("整理合成交接资料", 1)["batch_id"]
                    api.upload(task, original)
                    self.assertEqual(wait_complete(api, task)["state"], "complete")
                    state.update(task=task, phase="start")
                    driver.click(app.root, "多文件工作台")
                    return False
                view = app.files_view
                win = view.win
                windows = [w for w in win.winfo_children() if w.winfo_class() == "Toplevel"]
                phase = state["phase"]
                if phase == "start":
                    if view.busy or not win.winfo_viewable() or view.selected != state["task"]:
                        return False
                    state["client"] = view.api
                    view.prompt.insert("1.0", "下一项未提交任务")
                    self.assertEqual(view.source_btn.cget("text"), "保存原始表格" if book else "查看原文")
                    view.source_btn.invoke()
                    state["phase"] = "hold"
                    return False
                if phase == "hold":
                    if not held.is_set():
                        return False
                    win.tk.call(win.protocol("WM_DELETE_WINDOW"))
                    win.update_idletasks()
                    self.assertFalse(win.winfo_viewable())
                    if reopen_before:
                        driver.click(app.root, "多文件工作台")
                        win.update_idletasks()
                        self.assertTrue(win.winfo_viewable())
                    release.set()
                    state["phase"] = "no_old_result"
                    return False
                if view.busy or view._revisit_pending:
                    return False
                if phase == "no_old_result":
                    self.assertFalse(windows, "dismissed read created a stale original-file popup")
                    self.assertFalse(named.exists(), "dismissed save wrote bytes after same-task reopening")
                    self.assertEqual(recorded, [(state["task"], 0)])
                    if not reopen_before:
                        driver.click(app.root, "多文件工作台")
                    state["phase"] = "fresh"
                    return False
                if phase == "fresh":
                    if not win.winfo_viewable() or not view.source_btn.winfo_viewable():
                        return False
                    self.assertEqual(view.selected, state["task"])
                    view.source_btn.invoke()
                    state["phase"] = "done"
                    return False
                self.assertEqual(recorded, [(state["task"], 0)] * 2)
                if book:
                    self.assertEqual(named.read_bytes(), raw)
                    self.assertFalse(windows)
                else:
                    popup, = windows
                    output, = (w for w in children(popup) if isinstance(w, ScrolledText))
                    self.assertEqual(output.get("1.0", "end-1c").encode(), raw)
                    popup.destroy()
                self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一项未提交任务")
                with closing(sqlite3.connect(db)) as connection:
                    self.assertEqual(connection.execute("SELECT id FROM workbench_tasks").fetchall(), [(state["task"],)])
                return True

            try:
                with patch.object(LocalAPI, api_method, read), patch("tkinter.filedialog.asksaveasfilename",
                        return_value=str(named)) as picker, patch("server.ask_model", side_effect=AssertionError) as model:
                    driver.run_app(db, drive)
                    self.assertEqual(picker.call_count, 2 if book else 0)
                    model.assert_not_called()
            finally:
                release.set()
                state.clear()
                gc.collect()
