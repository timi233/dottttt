"""Actual Tk/LocalAPI; synthetic source files and automated chooser only."""
import gc
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from desktop import Desktop, LocalAPI
from test_server import live


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class AttachmentOrderExamplesNative(TestCase):
    def test_keep_draft_and_require_new_confirmation_and_new_files(self):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.addCleanup(gc.collect)
        folder = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(folder / "tasks.db", model="synthetic")))
        root = tk.Tk()

        def close():
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)
            root.destroy()

        self.addCleanup(close)
        # A one-line row would clip the version action at 120 DPI and minimum width.
        if root.tk.call("tk", "windowingsystem") == "x11":
            root.tk.call("tk", "scaling", 120 / 72)
        view = Desktop(root, api)
        root.geometry("650x480")

        def wait_for(ready):
            until = monotonic() + 10
            while monotonic() < until:
                root.update()
                if not view.busy and ready():
                    return
                sleep(.02)
            self.fail(view.status.get())

        def confirm_and_attach(bodies):
            old = view.selected
            view.new_btn.invoke()
            wait_for(lambda: view.selected != old)
            self.assertEqual(api.task(view.selected)["files"], [])
            paths = []
            for i, body in enumerate(bodies):
                path = folder / f"{i}.txt"
                path.write_text(body, encoding="utf-8")
                paths.append(str(path))
            with patch("tkinter.filedialog.askopenfilenames", return_value=paths):
                view.add_btn.invoke()
            wait_for(lambda: view.items[view.selected]["state"] == "complete")
            return view.output.get("1.0", "end-1c")

        wait_for(lambda: "已连接" in view.status.get())
        view.prompt.insert("1.0", "总结这两份记录，判断下一步应该找谁。")
        view.count.insert(0, "2")
        self.assertIn("未给出结论", confirm_and_attach(("备注：OLD-RIVER", "备注：OLD-HILL")))
        root.update()
        original, = api.tasks()
        self.assertTrue(view.sources.winfo_ismapped())
        view.prompt.insert("1.0", "尚未提交  ")
        view.count.insert(0, "2")
        view.text_only.set(True)
        view.toggle_mode()
        for button in (view.date_btn, view.version_btn, view.version_change_btn):
            self.assertTrue(button.winfo_ismapped())
            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
            button.invoke()
            self.assertEqual(view.prompt.get("1.0", "end-1c"), "尚未提交  ")
            self.assertTrue(view.text_only.get())
        view.prompt.delete("1.0", "end")
        view.version_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "按版本号排序")
        self.assertFalse(view.text_only.get())
        self.assertEqual(view.count.get(), "2")
        self.assertEqual(api.tasks(), [original])
        versions = ("版本号：1.2", "Version: 1.10")
        text = confirm_and_attach(versions)
        self.assertIn("最高版本 · 1.10：附件 2", text)
        self.assertNotIn("OLD-RIVER", text)
        # The verified result keeps its own originals, not the preceding
        # withheld task's sources. Each slot is independently opened in Tk.
        result = api.task(view.selected)["result"]
        self.assertEqual(result["mode"], "literal-fields")
        self.assertEqual([(source["filename"], source["sha256"]) for source in result["files"]],
                         [(f"{i}.txt", sha256(body.encode("utf-8")).hexdigest())
                          for i, body in enumerate(versions)])
        self.assertTrue(view.sources.winfo_ismapped())
        self.assertEqual(len(view.source_selection["values"]), 2)
        for i, body in enumerate(versions):
            view.source_selection.current(i)
            view.source_btn.invoke()
            wait_for(lambda: view.status.get() == "已打开本机原文。")
            popup, = [widget for widget in root.winfo_children() if isinstance(widget, tk.Toplevel)]
            preview, = [widget for frame in popup.winfo_children() for widget in frame.winfo_children()
                        if isinstance(widget, ScrolledText)]
            self.assertEqual(preview.get("1.0", "end-1c"), body)
            close, = [widget for widget in popup.winfo_children() if isinstance(widget, ttk.Button)]
            self.assertEqual(close.cget("text"), "关闭原文")
            close.invoke()
        self.assertEqual(view.output.get("1.0", "end-1c"), text)
        view.date_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "按日期排序")
        self.assertEqual(len(api.tasks()), 2)
        view.count.insert(0, "2")
        text = confirm_and_attach(("日期：2024-02-29", "备注：无日期"))
        self.assertIn("未排序", text)
        self.assertNotIn("最晚日期", text)
        view.version_change_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "按版本比较这些附件的「负责人」")
        self.assertEqual(view.prompt.get("sel.first", "sel.last"), "负责人")
        self.assertEqual(len(api.tasks()), 3)
        view.count.insert(0, "2")
        text = confirm_and_attach(("版本号：1.10\n负责人：青竹", "Version: 1.2\n负责人：晴岚"))
        self.assertIn("1.2 → 1.10：变化", text)
        self.assertNotIn("OLD-RIVER", text)
        self.assertEqual(api.task(original["batch_id"]), original)
        model.assert_not_called()
