"""Keyboard reading starts at the visible beginning of each native Workbench result."""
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


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "native Linux Tk required")
class WorkbenchResultReading(unittest.TestCase):
    def test_keyboard_anchor_matches_visible_result_and_survives_unchanged_refresh(self):
        self._read_results(False)

    def test_high_dpi_small_window_pages_through_report_and_restores_collecting_controls(self):
        import tkinter as tk
        display = tk.Tk()
        display.withdraw()
        original = display.tk.call("tk", "scaling")
        try:
            display.tk.call("tk", "scaling", 2.0)
            self.assertGreater(float(display.tk.call("tk", "scaling")), 1.9)
            self._read_results(True)
        finally:
            try:
                display.tk.call("tk", "scaling", original)
                self.assertEqual(display.tk.call("tk", "scaling"), original)
            finally:
                display.destroy()

    def _read_results(self, compact):
        with TemporaryDirectory() as folder:
            db = Path(folder).resolve() / "synthetic.sqlite"
            driver = native.OrdinaryMemoryNative()
            rows, calls, phase = [], [], []
            reading = {}
            before = []
            request = LocalAPI.request

            def record(api, path, data=None, **kwargs):
                if len(rows) == 2:
                    calls.append((path, data is not None))
                return request(api, path, data, **kwargs)

            def snapshot():
                with closing(sqlite3.connect(db)) as con:
                    return con.execute("SELECT id, outcome, result FROM workbench_tasks ORDER BY id").fetchall()

            def drive(app):
                if not app.snapshot:
                    return False
                if not phase:
                    control = LocalAPI(app.api.port)
                    if compact:
                        reading["collecting"] = control.create("留待收件", None)["batch_id"]
                    for label in ("秋", "春"):
                        ident = control.create("整理资料", 1)["batch_id"]
                        sample = db.parent / (label + ".txt")
                        sample.write_text("\n".join(f"{label}季第{n}行" for n in range(45)), encoding="utf-8")
                        control.upload(ident, sample)
                        row = wait_complete(control, ident)
                        self.assertEqual((row["state"], row["result"]["mode"]), ("complete", "offline"))
                        rows.append((ident, row["result"]["text"]))
                    before.extend(snapshot())
                    driver.click(app.root, "多文件工作台 ↗")
                    app.files_window.geometry("700x500" if compact else "720x520")
                    phase.append("open")
                    return False
                view = app.files_view
                if view.busy or not view.win.winfo_viewable() or len(view.items) != (3 if compact else 2):
                    return False
                reader = view.output

                def key(seq):
                    self.assertIs(view.win.focus_get(), reader)
                    reader.event_generate(seq)
                    view.win.update_idletasks()

                if phase[-1] == "open":
                    if compact:
                        self.assertEqual((view.win.winfo_width(), view.win.winfo_height()), (700, 500))
                        self.assertGreater(float(view.win.tk.call("tk", "scaling")), 1.9)
                        view.prompt.insert("1.0", "下一批任务的未发草稿")
                    calls.clear()
                    view.win.focus_force()
                    reader.focus_set()
                    # Start away from the top of A as an ordinary keyboard reader.
                    key("<Control-End>")
                    self.assertGreater(reader.yview()[0], .30)
                    ident, text = next(row for row in rows if row[0] != view.selected)
                    reading.update(id=ident, text=text)
                    view.tree.selection_set(ident)
                    phase.append("switch")
                    return False
                if phase[-1] == "switch":
                    if view.selected != reading["id"]:
                        return False
                    self.assertIn(reading["text"], reader.get("1.0", "end-1c"))
                    self.assertLess(reader.yview()[0], .01)
                    # User sees the first line: Shift+Right must select its
                    # first character, not the last line of the new result.
                    key("<Shift-Right>")
                    sel = reader.tag_ranges("sel")
                    at = reader.index("insert")
                    self.assertTrue(sel, f"keyboard starts at {at}, not the visible first line")
                    self.assertEqual(tuple(map(str, sel)), ("1.0", "1.1"))
                    self.assertLess(reader.yview()[0], .01)
                    key("<Next>")
                    self.assertGreater(reader.yview()[0], .01)
                    key("<Shift-Right>")
                    reading["position"] = (reader.index("insert"), tuple(map(str, reader.tag_ranges("sel"))),
                                           reader.index("@0,0"))
                    self.assertEqual(calls, [], "local result navigation must not access the service")
                    view.refresh_btn.invoke()
                    phase.append("refresh")
                    return False
                if phase[-1] == "collecting":
                    if view.selected != reading["collecting"]:
                        return False
                    self.assertTrue(view.add_btn.winfo_viewable())
                    self.assertTrue(view.add_btn.instate(["!disabled"]))
                    self.assertTrue(view.start_btn.winfo_viewable())
                    self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一批任务的未发草稿")
                    self.assertEqual(calls, [("/api/config", False), ("/api/tasks", False)])
                    self.assertEqual(snapshot(), before)
                    return True
                self.assertIs(view.win.focus_get(), reader)
                self.assertEqual((reader.index("insert"), tuple(map(str, reader.tag_ranges("sel"))),
                                  reader.index("@0,0")), reading["position"])
                self.assertEqual(reader.cget("state"), "disabled")
                self.assertEqual(calls, [("/api/config", False), ("/api/tasks", False)])
                self.assertEqual(snapshot(), before)
                if compact:
                    # Read each non-empty logical line from a real visible
                    # position by paging, not by asking Tk to see its index.
                    key("<Control-Home>")
                    lines = reader.get("1.0", "end-1c").splitlines()
                    unseen = {f"{n}.{pos}" for n, line in enumerate(lines, 1) if line
                              for pos in (0, len(line) - 1)}
                    for _ in range(len(lines) * 2):
                        unseen = {pos for pos in unseen if reader.bbox(pos) is None}
                        if not unseen:
                            break
                        top = reader.yview()[0]
                        key("<Next>")
                        self.assertGreater(reader.yview()[0], top, "Page Down stalled before end of report")
                    self.assertFalse(unseen, "the first and last character of every report row should be reachable")
                    self.assertFalse(view.upload_actions.winfo_ismapped())
                    view.tree.selection_set(reading["collecting"])
                    phase.append("collecting")
                    return False
                return True

            try:
                with patch.object(LocalAPI, "request", record), patch("server.ask_model",
                        side_effect=AssertionError("offline fixture must not infer")) as model:
                    driver.run_app(db, drive)
                    model.assert_not_called()
            finally:
                gc.collect()
