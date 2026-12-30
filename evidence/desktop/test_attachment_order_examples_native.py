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

    def test_jump_to_line_is_local_and_bound_to_the_open_original(self):
        import tkinter as tk
        from threading import Event
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText
        from test_docx_evidence import document

        self.addCleanup(gc.collect)
        folder = Path(self.enterContext(TemporaryDirectory()))
        guard = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        api = LocalAPI(self.enterContext(live(folder / "synthetic.db")))
        body = "\r\n".join(f"合成行-{i:03d}" for i in range(1, 81)) + "\r\n"
        sources = [("同名.TXT", ("\ufeff" + body).encode()),
                   ("同名.TXT", "另一原件\n乙".encode()),
                   ("记录.LOG", b"first\n\nthird"),
                   ("说明.md", b"a\nb\n"),
                   ("结构.csv", b"a,b\n1,2"),
                   ("资料.docx", document("正文第 35 段：只是原文字面内容"))]
        task = api.create("请总结这些文件。", len(sources))["batch_id"]
        for slot, (name, raw) in enumerate(sources):
            unique = folder / str(slot)
            unique.mkdir()
            path = unique / name
            path.write_bytes(raw)
            api.upload(task, path)
        deadline = monotonic() + 8
        while api.task(task)["state"] != "complete" and monotonic() < deadline:
            sleep(.02)
        self.assertEqual(api.task(task)["state"], "complete")
        root = tk.Tk()

        def cleanup():
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(timer)
            root.destroy()
        self.addCleanup(cleanup)
        view = Desktop(root, api)
        root.geometry("650x480")

        def wait_for(condition):
            deadline = monotonic() + 10
            while monotonic() < deadline:
                root.update()
                if not view.busy and condition():
                    return
                sleep(.02)
            self.fail(view.status.get())

        def widgets(widget):
            for child in widget.winfo_children():
                yield child
                yield from widgets(child)

        def select(slot):
            view.source_selection.current(slot)
            view.source_selection.event_generate("<<ComboboxSelected>>")
            root.update()

        def popups():
            return [p for p in root.winfo_children() if isinstance(p, tk.Toplevel)]

        wait_for(lambda: view.selected == task and view.source_btn.winfo_ismapped())
        with patch.object(api, "request", wraps=api.request) as requests:
            for slot, (name, _) in enumerate(sources):
                select(slot)
                before = requests.call_count
                view.source_btn.invoke()
                wait_for(lambda: len(popups()) == 1)
                self.assertEqual(requests.call_count, before + 1)
                self.assertEqual(requests.call_args.args, (api.path(task) + f"/sources/{slot}", {}))
                self.assertTrue(requests.call_args.kwargs["source_preview"])
                window, = popups()
                children = list(widgets(window))
                text, = [w for w in children if isinstance(w, ScrolledText)]
                entries = [w for w in children if isinstance(w, ttk.Entry)]
                buttons = [w for w in children if isinstance(w, ttk.Button) and w.cget("text") == "跳到行"]
                if slot < 4:
                    entry, = entries
                    button, = buttons
                    n, expected = [(76, "合成行-076"), (2, "乙"), (2, "\n"), (2, "b")][slot]
                    entry.insert(0, str(n))
                    entry.focus_force()
                    root.update()
                    entry.event_generate("<Return>")
                    root.update()
                    positions = text.tag_ranges("source_line")
                    self.assertEqual(str(positions[0]), f"{n}.0")
                    self.assertEqual(text.get(*positions), expected)
                    self.assertIsNotNone(text.dlineinfo(f"{n}.0"))
                    if slot == 0:
                        self.assertEqual(text.get("1.0", "end-1c"), body)
                        feedback, = [w for w in children if isinstance(w, ttk.Label)
                                     and w.cget("textvariable")]

                        def message():
                            return window.getvar(str(feedback.cget("textvariable")))

                        # Invalid input in the same verified preview preserves
                        # the previous physical line (including CRLF boundaries).
                        marked_range = tuple(map(str, positions))
                        invalid_message = "请输入有效的原文行号。"
                        for invalid, error in (("0", invalid_message), ("81", "原文只有 80 行。"),
                                               ("-1", invalid_message), ("1.2", invalid_message),
                                               ("１００００", invalid_message)):
                            entry.delete(0, "end")
                            entry.insert(0, invalid)
                            button.invoke()
                            marked = text.tag_ranges("source_line")
                            self.assertEqual(message(), error)
                            self.assertEqual(tuple(map(str, marked)), marked_range)
                            self.assertEqual(text.get(*marked), expected)

                        entry.delete(0, "end")
                        entry.insert(0, "80")
                        button.invoke()
                        root.update()
                        corrected = text.tag_ranges("source_line")
                        self.assertEqual(str(corrected[0]), "80.0")
                        self.assertEqual(text.get(*corrected), "合成行-080")
                        self.assertIsNotNone(text.dlineinfo("80.0"))
                        self.assertEqual(message(), "已定位到原文第 80 行。")

                        # ABA: the same filename, slot, and selection index
                        # again are not a fresh authorization for an old popup.
                        # Even invalid input must discard a stale marker.
                        select(1)
                        select(0)
                        for raw in ("0", "76"):
                            entry.delete(0, "end")
                            entry.insert(0, raw)
                            button.invoke()
                            self.assertFalse(text.tag_ranges("source_line"))
                            self.assertEqual(message(), "已切换附件或任务，请重新打开原文。")
                else:
                    self.assertFalse(buttons, "Word paragraphs and CSV rows are not text-file line numbers")
                    self.assertEqual(len(entries), int(slot == 5), name)
                    self.assertIn("a,b" if slot == 4 else "只是原文字面内容", text.get("1.0", "end-1c"))
                self.assertEqual(requests.call_count, before + 1, "locating text must not issue another request")
                window.destroy()
                root.update()

            # Finish a genuine HTTP read after the user switches to another slot.
            ready, release = Event(), Event()
            original = api.preview_source
            def delayed(batch, index):
                text = original(batch, index)
                ready.set()
                if not release.wait(5):
                    raise AssertionError("fixture release did not arrive")
                return text
            with patch.object(api, "preview_source", side_effect=delayed):
                select(0)
                before = requests.call_count
                view.source_btn.invoke()
                try:
                    self.assertTrue(ready.wait(4))
                    select(1)
                finally:
                    release.set()
                wait_for(lambda: "未打开上一份原文" in view.status.get())
                self.assertEqual(popups(), [])
                self.assertEqual(requests.call_count, before + 1)
        guard.assert_not_called()
