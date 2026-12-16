"""Real Tk and local HTTPS-independent preview; no model or device."""
from base64 import b64encode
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
from test_docx_evidence import QUERY, document
from test_server import live


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class WithheldEvidenceNative(TestCase):
    def setUp(self):
        # Retire Tk wrapper cycles on the owner thread before the next worker starts.
        self.addCleanup(gc.collect)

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

    def test_word_withheld_can_reselect_exact_originals_and_check_one_field(self):
        import tkinter as tk

        directory = Path(self.enterContext(TemporaryDirectory()))
        guard = self.enterContext(patch("server.ask_model", side_effect=AssertionError("never infer")))
        api = LocalAPI(self.enterContext(live(directory / "word.sqlite")))
        original = api.create("请总结三份 Word，判断先做哪项。", 3)["batch_id"]
        paths, evidence = [], []
        for i in range(1, 4):
            folder = directory / str(i)
            folder.mkdir()
            path = folder / "同名.docx"
            quote = f"负责人：合成人员{i}"
            raw = document("初始段落", quote)
            path.write_bytes(raw)
            paths.append(str(path))
            evidence.append(dict(attachment=i, paragraph=2, quote=quote, sha256=sha256(raw).hexdigest()))
            api.request(api.path(original) + "/files", {"event_id": f"source-{i}", "filename": path.name,
                                                      "data": b64encode(raw).decode("ascii")})

        root = tk.Tk()
        view = None
        try:
            if root.tk.call("tk", "windowingsystem") == "x11":
                root.tk.call("tk", "scaling", 144 / 72)
            view = Desktop(root, api)
            root.geometry("650x480")

            def wait_for(condition):
                until = monotonic() + 10
                while monotonic() < until:
                    root.update()
                    if not view.busy and condition():
                        return
                    sleep(.02)
                self.fail(view.status.get())

            wait_for(lambda: view.selected == original and view.items[original]["state"] == "complete")
            old = api.task(original)["result"]
            self.assertEqual(old["mode"], "attachment-withheld")
            before = view.output.get("1.0", "end-1c")
            self.assertIn("未给出结论", before)
            self.assertFalse(any(row["quote"] in before for row in evidence))
            self.assertIn(QUERY, before)
            # At the minimum high-DPI window and after a resize round trip,
            # both original and recovery buttons keep their full usable width.
            for geometry in ("650x480", "950x660", "700x525", "650x480"):
                root.geometry(geometry)
                root.update()
                for button in (view.source_btn, view.word_reask_btn):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertEqual(button.winfo_width(), button.winfo_reqwidth())
                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                         view.sources.winfo_rootx() + view.sources.winfo_width())
                    self.assertEqual(str(button["state"]), "normal")
            with patch.object(api, "file_types", return_value=(".txt", ".xlsx")):
                view.refresh_btn.invoke()
                wait_for(lambda: "未声明支持添加 Word" in view.output.get("1.0", "end-1c"))
                self.assertFalse(view.word_reask_btn.winfo_ismapped())
                self.assertEqual(str(view.source_btn["state"]), "normal")
            view.refresh_btn.invoke()
            wait_for(lambda: view.word_reask_btn.winfo_ismapped())

            view.prompt.insert("1.0", "我的另一条草稿")
            view.word_reask_btn.invoke()
            self.assertEqual(view.prompt.get("1.0", "end-1c"), "我的另一条草稿")
            self.assertEqual(len(api.tasks()), 1)
            view.prompt.delete("1.0", "end")
            view.word_reask_btn.invoke()
            self.assertEqual(view.prompt.get("1.0", "end-1c"), QUERY)
            self.assertEqual(len(api.tasks()), 1)
            view.count.insert(0, "3")
            view.new_btn.invoke()
            wait_for(lambda: view.selected != original and view.selected is not None)
            second = view.selected
            self.assertFalse(view.word_reask_btn.winfo_ismapped())
            self.assertEqual(api.task(second)["files"], [])
            with patch.object(api, "file_types", return_value=(".txt", ".xlsx")):
                view.refresh_btn.invoke()
                wait_for(lambda: not view.word_available)
                with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(paths)):
                    view.add_btn.invoke()
                self.assertIn("没有发送任何附件", view.status.get())
                self.assertEqual(api.task(second)["ready"], 0)
            view.refresh_btn.invoke()
            wait_for(lambda: view.word_available)

            spoof = directory / "无效.docx"
            spoof.write_bytes(b"not a Word document")
            for picked in ((str(spoof),), tuple(paths)):
                with patch("tkinter.filedialog.askopenfilenames", return_value=picked) as choose:
                    view.add_btn.invoke()
                    self.assertIn("*.docx", str(choose.call_args.kwargs["filetypes"]))
                if len(picked) == 1:
                    wait_for(lambda: "停止" in view.status.get())
                    self.assertEqual(api.task(second)["ready"], 0)
            wait_for(lambda: view.items[second]["state"] == "complete")
            receipt = api.task(second)["result"]
            self.assertEqual(receipt["mode"], "literal-fields")
            self.assertEqual(receipt["word_citations"], {"task_id": second, "sources": evidence})
            self.assertEqual(api.task(original)["result"], old)
            for i, proof in enumerate(evidence):
                self.assertIn(proof["quote"], api.preview_source(original, i))
            self.assertEqual(len(api.tasks()), 2)
            guard.assert_not_called()
        finally:
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)
            root.destroy()
            root = view = None
            gc.collect()
