"""A withheld multi-sheet batch must not steer the owner into text-only sorting."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from desktop import Desktop, LocalAPI, SHEET_EXAMPLE
from test_server import live
from test_xlsx_intake import packed, parts, sheet


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class WithheldSpreadsheetNextStep(TestCase):
    def test_from_two_withheld_workbooks_to_explicit_single_sheet_filter(self):
        import tkinter as tk
        from hashlib import sha256

        self.addCleanup(gc.collect)
        directory = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        api = LocalAPI(self.enterContext(live(directory / "r107.sqlite")))
        old = api.create("请根据这两份库存表概括本周的进展", 2)["batch_id"]
        paths = []
        for index, label in enumerate(("蓝架-427", "青架-638")):
            subdir = directory / str(index)
            subdir.mkdir()
            p = subdir / "同名库存.xlsx"
            raw = packed(parts(sheet(f'<row r="9"><c r="A9" t="inlineStr"><is><t>{label}</t></is></c>'
                                     '<c r="B9" t="inlineStr"><is><t>通过</t></is></c></row>')))
            p.write_bytes(raw)
            api.upload(old, p)
            paths.append(p)
        root = tk.Tk()
        def close():
            for cb in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(cb)
            root.destroy()
        self.addCleanup(close)
        view = Desktop(root, api)
        def until(predicate):
            deadline = monotonic() + 10
            while monotonic() < deadline:
                root.update()
                if not view.busy and predicate():
                    return
                sleep(.02)
            self.fail(view.status.get())
        until(lambda: view.selected == old and view.items[old]["state"] == "complete")
        saved = api.task(old)
        self.assertEqual(saved["result"]["mode"], "attachment-withheld")
        details = lambda: view.output.get("1.0", "end-1c")
        self.assertNotIn("日期与版本例句", details(), "表格原件不能用于仅支持 TXT/LOG/MD 的排序操作")
        self.assertIn("表格筛选", details())
        self.assertIn("预计文件数填 1", details())
        self.assertNotIn("青架-638", details())
        self.assertNotIn("蓝架-427", details())
        with patch.object(api, "file_types", return_value=(".txt", ".docx")):
            view.refresh_btn.invoke()
            until(lambda: not view.sheet_btn.winfo_ismapped())
            self.assertNotIn("表格筛选", details())
            self.assertIn("未声明支持添加 Excel", details())
        view.refresh_btn.invoke()
        until(lambda: view.sheet_btn.winfo_ismapped() and "表格筛选" in details())
        view.sheet_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), SHEET_EXAMPLE)
        self.assertEqual([t["batch_id"] for t in api.tasks()], [old])
        view.count.insert(0, "1")
        view.new_btn.invoke()
        until(lambda: view.selected not in (None, old))
        fresh = view.selected
        self.assertEqual(api.task(fresh)["files"], [])
        with patch("tkinter.filedialog.askopenfilenames", return_value=(str(paths[1]),)):
            view.add_btn.invoke()
        until(lambda: view.items[fresh]["state"] == "complete")
        result = api.task(fresh)["result"]
        self.assertEqual(result["mode"], "literal-fields")
        self.assertEqual(result["files"], [{"filename": paths[1].name, "sha256": sha256(paths[1].read_bytes()).hexdigest()}])
        self.assertIn("青架-638", result["text"])
        self.assertIn("A9", result["text"])
        self.assertNotIn("蓝架-427", result["text"])
        self.assertEqual(api.task(old), saved)
        model.assert_not_called()
