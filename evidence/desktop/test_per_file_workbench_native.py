"""Real Tk controls, LocalAPI, and the batch worker; only the file chooser is automated."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from desktop import Desktop, EVIDENCE_EXAMPLE, LocalAPI
from test_server import live


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class PerFileWorkbenchNative(TestCase):
    def test_insert_without_replacing_then_process_three_originals(self):
        import tkinter as tk

        directory = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(directory / "tasks.db", model="synthetic")))
        root = tk.Tk()
        self.addCleanup(root.destroy)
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
        view.count.insert(0, "3")
        view.text_only.set(True)
        view.toggle_mode()
        view.prompt.insert("1.0", "保留这份草稿")
        view.evidence_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "保留这份草稿")
        self.assertTrue(view.text_only.get())
        view.prompt.delete("1.0", "end")
        view.evidence_btn.invoke()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), EVIDENCE_EXAMPLE)
        self.assertFalse(view.text_only.get())
        self.assertTrue(view.count.instate(["!disabled"]))
        self.assertEqual(view.count.get(), "3")
        self.assertEqual(api.tasks(), [])
        view.new_btn.invoke()
        wait_for(lambda: view.selected is not None)
        paths = []
        for i, source in enumerate(("负责人：陆宁", "职务：主任", "负责人：许川")):
            path = directory / f"{i}.txt"
            path.write_text(source, encoding="utf-8")
            paths.append(str(path))
        with patch("tkinter.filedialog.askopenfilenames", return_value=paths):
            view.add_btn.invoke()
        wait_for(lambda: view.items[view.selected]["state"] == "complete")
        output = view.output.get("1.0", "end-1c")
        for needle in ("原文字段核对 · 未调用模型", "原文：负责人：陆宁", "缺少精确字段", "原文：负责人：许川"):
            self.assertIn(needle, output)
        self.assertEqual(len(api.tasks()), 1)
        model.assert_not_called()
