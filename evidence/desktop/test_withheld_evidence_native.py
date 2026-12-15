"""Real Tk and local HTTPS-independent preview; no model or device."""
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
class WithheldEvidenceNative(TestCase):
    def test_four_sources_with_duplicate_names_are_explicitly_opened(self):
        import tkinter as tk
        from tkinter.scrolledtext import ScrolledText
        from tkinter import ttk

        directory = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("must withhold")))
        api = LocalAPI(self.enterContext(live(directory / "tasks.db", model="synthetic")))
        root = tk.Tk()
        def close_root():
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)
            root.destroy()

        self.addCleanup(close_root)
        view = Desktop(root, api)

        def wait_for(condition):
            until = monotonic() + 10
            while monotonic() < until:
                root.update()
                if not view.busy and condition():
                    return
                sleep(.02)
            self.fail(view.status.get())

        wait_for(lambda: "已连接" in view.status.get())
        expected = ("会议原稿一", "会议修订稿二", "晚间批注三", "再次核对四\n")
        view.count.insert(0, str(len(expected)))
        view.prompt.insert("1.0", "总结这些会议记录，再判断下一步。")
        view.new_btn.invoke()
        wait_for(lambda: view.selected is not None)
        paths = []
        for i, source in enumerate(expected):
            folder = directory / str(i)
            folder.mkdir()
            path = folder / "记录.txt"
            path.write_text(source, encoding="utf-8")
            paths.append(str(path))
        with patch("tkinter.filedialog.askopenfilenames", return_value=paths):
            view.add_btn.invoke()
        wait_for(lambda: view.items[view.selected]["state"] == "complete")
        output = view.output.get("1.0", "end-1c")
        self.assertIn("附件问答 · 未给出结论", output)
        self.assertIn("尚不能核实", output)
        self.assertEqual(output.count("记录.txt"), len(expected))
        self.assertEqual(len(view.source_selection["values"]), len(expected))
        self.assertTrue(view.sources.winfo_ismapped())
        self.assertFalse(any(isinstance(child, tk.Toplevel) for child in root.winfo_children()))
        for i, raw in enumerate(expected):
            self.assertNotIn(raw.strip(), output)
            view.source_selection.current(i)
            view.source_btn.invoke()
            wait_for(lambda: "已打开本机原文" in view.status.get())
            popups = [child for child in root.winfo_children() if isinstance(child, tk.Toplevel)]
            self.assertEqual(len(popups), 1)
            popup = popups[0]
            preview = next(child for frame in popup.winfo_children()
                           for child in frame.winfo_children()
                           if isinstance(child, ScrolledText))
            self.assertEqual(preview.get("1.0", "end-1c"), raw)
            close = next(child for child in popup.winfo_children() if isinstance(child, ttk.Button))
            close.invoke()
        model.assert_not_called()
