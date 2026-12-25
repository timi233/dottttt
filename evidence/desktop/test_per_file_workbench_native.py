"""Real Tk controls, LocalAPI, and the batch worker; only the file chooser is automated."""
import gc
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from threading import Event
from unittest import TestCase, skipUnless
from unittest.mock import patch
from weakref import ref

from desktop import Desktop, EVIDENCE_EXAMPLE, LocalAPI
from test_server import live


@skipUnless(os.getenv("DISPLAY") or sys.platform in ("darwin", "win32"), "native display required")
class PerFileWorkbenchNative(TestCase):
    def workbench(self):
        import tkinter as tk

        # Keep the UI alive until the local HTTP service/worker has stopped.
        # Its widget graph can otherwise be collected by the next request thread.
        owners = []

        def retire_on_tk_thread():
            witnesses = tuple(ref(owner) for owner in owners)
            owners.clear()
            gc.collect()
            self.assertTrue(all(witness() is None for witness in witnesses),
                            "destroyed workbench still holds a native Tk owner")

        # unittest cleanup is LIFO: close window, join HTTP service, then retire Tk.
        self.addCleanup(retire_on_tk_thread)
        directory = Path(self.enterContext(TemporaryDirectory()))
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        api = LocalAPI(self.enterContext(live(directory / "tasks.db", model="synthetic")))
        root = tk.Tk()

        def close():
            # Cancel this fixture's recurring poll/tick before destroying Tcl.
            for pending in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(pending)
            root.destroy()

        self.addCleanup(close)
        owners.append(root)
        view = Desktop(root, api)
        owners.append(view)

        def wait_for(condition):
            until = monotonic() + 10
            while monotonic() < until:
                root.update()
                if not view.busy and condition():
                    return
                sleep(.02)
            self.fail(view.status.get())

        wait_for(lambda: "已连接" in view.status.get())
        return directory, api, view, model, wait_for

    def test_insert_without_replacing_then_process_three_originals(self):
        directory, api, view, model, wait_for = self.workbench()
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

    def test_mixed_quality_batch_reports_both_conflict_and_unreadable_slot(self):
        directory, _, view, model, wait_for = self.workbench()
        view.count.insert(0, "3")
        view.prompt.insert("1.0", "这三份附件的负责人都是谁？")
        view.new_btn.invoke()
        wait_for(lambda: view.selected is not None)
        paths = []
        for slot, body in enumerate(("负责人：甲案", "负责人：旧案\n> 另附引文", "备注：演练\n负责人：乙案")):
            folder = directory / str(slot)
            folder.mkdir()
            path = folder / "same.txt"
            path.write_text(body, encoding="utf-8")
            paths.append(str(path))
        with patch("tkinter.filedialog.askopenfilenames", return_value=paths):
            view.add_btn.invoke()
        wait_for(lambda: view.items[view.selected]["state"] == "complete")
        output = view.output.get("1.0", "end-1c")
        self.assertIn("附件 1 第 1 行 和 附件 3 第 2 行 的值不同", output)
        self.assertIn("附件 2 无法核对", output)
        for hidden in ("甲案", "乙案", "旧案"):
            self.assertNotIn(hidden, output)
        self.assertIn("未给出已核对的值", output)
        model.assert_not_called()

    def test_three_file_receipt_updates_original_task_without_stealing_current_selection(self):
        directory, api, view, model, wait_for = self.workbench()
        a = api.create("三份原件核对", 3)["batch_id"]
        b = api.create("正在查看另一任务", 2)["batch_id"]
        view.refresh_btn.invoke()
        wait_for(lambda: b in view.items and a in view.items)
        view.tree.selection_set(a)
        view.win.update()
        self.assertEqual(view.selected, a)
        paths = []
        for i in range(3):
            path = directory / f"original-{i}.txt"
            path.write_text(f"Field: {i}", encoding="utf-8")
            paths.append(str(path))

        # Delay delivery of the third real HTTP response after it has committed;
        # the user can continue browsing tasks without cancelling the upload.
        committed, release = Event(), Event()
        original = api.upload
        def delayed(batch, path):
            row = original(batch, path)
            if path == paths[-1]:
                committed.set()
                if not release.wait(5):
                    raise AssertionError("fixture did not release the receipt")
            return row
        with patch.object(api, "upload", side_effect=delayed) as uploads, \
                patch("tkinter.filedialog.askopenfilenames", return_value=paths):
            try:
                view.add_btn.invoke()
                self.assertTrue(committed.wait(5))
                view.tree.selection_set(b)
                view.win.update()
                self.assertEqual(view.selected, b)
                self.assertIn("正在查看另一任务", view.output.get("1.0", "end-1c"))
            finally:
                release.set()
            wait_for(lambda: not view.busy)
            self.assertEqual([call.args for call in uploads.call_args_list],
                             [(a, path) for path in paths])
        self.assertEqual(view.selected, b)
        self.assertEqual(view.tree.selection(), (b,))
        self.assertIn("正在查看另一任务", view.output.get("1.0", "end-1c"))
        self.assertNotIn("三份原件核对", view.output.get("1.0", "end-1c"))
        self.assertEqual(view.items[a]["ready"], 3)
        self.assertEqual([r["filename"] for r in api.task(a)["files"]],
                         [Path(path).name for path in paths])
        self.assertEqual(api.task(b)["files"], [])
        model.assert_not_called()

    def test_create_receipt_preserves_edited_next_task_form_and_does_not_submit_it(self):
        _, api, view, model, wait_for = self.workbench()
        view.prompt.insert("1.0", "先处理三份原件")
        view.count.insert(0, "3")
        committed, release = Event(), Event()
        original = api.create
        def delayed(instruction, expected):
            row = original(instruction, expected)
            committed.set()
            if not release.wait(5):
                raise AssertionError("fixture did not release the receipt")
            return row
        with patch.object(api, "create", side_effect=delayed) as create:
            try:
                view.new_btn.invoke()
                self.assertTrue(committed.wait(5))
                view.prompt.delete("1.0", "end")
                view.prompt.insert("1.0", "下一项还没写完")
                view.count.delete(0, "end")
                view.count.insert(0, "2")
                view.text_only.set(True)
                view.toggle_mode()
            finally:
                release.set()
            wait_for(lambda: not view.busy)
            create.assert_called_once_with("先处理三份原件", 3)
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一项还没写完")
        self.assertEqual(view.count.get(), "2")
        self.assertTrue(view.text_only.get())
        self.assertTrue(view.count.instate(["disabled"]))
        task, = api.tasks()
        self.assertEqual((task["instruction"], task["expected"], task["ready"]),
                         ("先处理三份原件", 3, 0))
        self.assertIn("尚未提交", view.status.get())

        # Only the user's second explicit click creates the next batch.
        # An unchanged form still clears normally after that exact receipt.
        view.text_only.set(False)
        view.toggle_mode()
        view.new_btn.invoke()
        wait_for(lambda: len(view.items) == 2)
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "")
        self.assertEqual(view.count.get(), "")
        self.assertFalse(view.text_only.get())
        self.assertEqual(sorted((t["expected"], t["instruction"]) for t in api.tasks()),
                         [(2, "下一项还没写完"), (3, "先处理三份原件")])
        model.assert_not_called()
