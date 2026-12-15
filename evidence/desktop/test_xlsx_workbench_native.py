"""Actual X11/Tk/LocalAPI, explicit save dialog with synthetic sheet bytes only."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from desktop import ClientError, Desktop, LocalAPI
from evidence.office.xlsx_fixture import synthetic_workbook
from test_server import live


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class XlsxWorkbenchNative(TestCase):
    def test_explicit_authoring_binary_save_cancel_stale_and_no_replace(self):
        import tkinter as tk

        folder = Path(self.enterContext(TemporaryDirectory()))
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(folder / "tasks.db", model="synthetic")))
        root = tk.Tk()

        def close():
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)
            root.destroy()

        self.addCleanup(close)
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.tk.call("tk", "scaling", 144 / 72)
        view = Desktop(root, api)
        root.geometry("650x480")

        def wait_until(predicate):
            until = monotonic() + 12
            while monotonic() < until:
                root.update()
                if not view.busy and predicate():
                    return
                sleep(.02)
            self.fail(view.status.get())

        wait_until(lambda: "已连接" in view.status.get())
        for button in (view.sheet_btn, view.evidence_btn, view.date_btn, view.version_btn, view.version_change_btn):
            self.assertTrue(button.winfo_ismapped())
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
        view.prompt.insert("1.0", "保留草稿  ")
        view.text_only.set(True)
        view.toggle_mode()
        view.sheet_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "保留草稿  ")
        self.assertTrue(view.text_only.get())
        self.assertEqual(api.tasks(), [])
        view.prompt.delete("1.0", "end")
        view.sheet_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列")
        self.assertEqual(view.prompt.get("sel.first", "sel.last"), "项目")
        self.assertFalse(view.text_only.get())
        self.assertEqual(api.tasks(), [])
        view.count.insert(0, "1")
        view.new_btn.invoke()
        wait_until(lambda: view.selected is not None)
        batch = view.selected
        self.assertEqual(api.task(batch)["files"], [])
        data = synthetic_workbook(flat=True)
        source = folder / "验收.XLSX"
        source.write_bytes(data)
        with patch("tkinter.filedialog.askopenfilenames", return_value=(str(source),)) as choose:
            view.add_btn.invoke()
            self.assertIn("*.xlsx", str(choose.call_args.kwargs["filetypes"]))
        wait_until(lambda: view.items[batch]["state"] == "complete")
        self.assertIn("项目!A3", view.output.get("1.0", "end-1c"))
        self.assertEqual(view.source_btn.cget("text"), "保存原始表格")
        self.assertTrue(view.source_btn.winfo_ismapped())
        with self.assertRaises(ClientError):
            api.download_workbook(batch, 0, "0" * 64)

        target = folder / "saved.xlsx"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=""):
            view.source_btn.invoke()
            wait_until(lambda: view.status.get() == "未保存表格。")
        self.assertFalse(target.exists())

        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(target)) as choose:
            view.source_btn.invoke()
            wait_until(lambda: "已核对并保存" in view.status.get())
            self.assertEqual(choose.call_args.kwargs["initialfile"], source.name)
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(any(isinstance(child, tk.Toplevel) for child in root.winfo_children()))

        target.write_bytes(b"preserve")
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(target)):
            view.source_btn.invoke()
            wait_until(lambda: "未覆盖" in view.status.get())
        self.assertEqual(target.read_bytes(), b"preserve")

        other = api.create("另一个附件任务", 1)
        late = folder / "late.xlsx"

        def change_task(**_kw):
            view.display(api.tasks(), other["batch_id"])
            return str(late)

        with patch("tkinter.filedialog.asksaveasfilename", side_effect=change_task):
            view.source_btn.invoke()
            wait_until(lambda: view.selected == other["batch_id"] and "未保存表格" in view.status.get())
        self.assertFalse(late.exists())
        provider.assert_not_called()
