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

    def test_invalid_later_selection_leaves_partial_batch_open_for_corrected_files(self):
        directory, api, view, model, wait_for = self.workbench()
        task = api.create(EVIDENCE_EXAMPLE, 2)["batch_id"]
        def original(name, body):
            path = directory / name
            path.write_text(body, encoding="utf-8")
            return str(path)
        kept = original("已收.txt", "负责人：甲")
        wrong = original("不应先写入.txt", "负责人：错")
        unsupported = original("不支持.pdf", "合成数据")
        correct = original("重新选择.txt", "负责人：乙")
        api.upload(task, kept)
        view.refresh_btn.invoke()
        wait_for(lambda: view.selected == task)
        self.assertEqual(view.items[task]["ready"], 1)
        draft = "下一项任务还未提交"
        view.prompt.insert("1.0", draft)
        # A native picker filter is only a hint: an OS chooser can return a
        # typed filename. The valid prefix would otherwise seal the batch.
        with patch.object(api, "upload", wraps=api.upload) as upload, \
                patch("tkinter.filedialog.askopenfilenames", return_value=(wrong, unsupported)):
            view.add_btn.invoke()
            wait_for(lambda: not view.busy)
            current = api.task(task)
            self.assertEqual((current["state"], [f["filename"] for f in current["files"]]),
                             ("collecting", [Path(kept).name]))
            upload.assert_not_called()
        self.assertIn("不支持.pdf", view.status.get())
        self.assertIn("本次没有发送任何附件", view.status.get())
        self.assertTrue(view.add_btn.instate(["!disabled"]))
        with patch("tkinter.filedialog.askopenfilenames", return_value=(correct,)):
            view.add_btn.invoke()
        wait_for(lambda: view.items[task]["state"] == "complete")
        self.assertEqual([f["filename"] for f in api.task(task)["files"]],
                         [Path(kept).name, Path(correct).name])
        self.assertEqual(view.prompt.get("1.0", "end-1c"), draft)
        self.assertEqual(len(api.tasks()), 1)
        model.assert_not_called()

    def test_too_many_distinct_new_names_does_not_seal_batch_but_replay_plus_one_fits(self):
        directory, api, view, model, wait_for = self.workbench()
        task = api.create(EVIDENCE_EXAMPLE, 2)["batch_id"]
        kept, extra, correct = [directory / name for name in ("最初.txt", "多选.txt", "正确.txt")]
        for p in (kept, extra, correct):
            p.write_text("负责人：" + p.stem, encoding="utf-8")
        view.refresh_btn.invoke()
        wait_for(lambda: view.selected == task)
        self.assertEqual(view.items[task]["ready"], 0)
        # Another client fills one slot *after* this view's list; do not
        # use the cached display to permit a selection that cannot fit.
        api.upload(task, kept)
        with patch.object(api, "upload", wraps=api.upload) as upload, \
                patch("tkinter.filedialog.askopenfilenames", return_value=(str(extra), str(correct))):
            view.add_btn.invoke()
            wait_for(lambda: not view.busy)
            current = api.task(task)
            self.assertEqual((current["state"], [f["filename"] for f in current["files"]]),
                             ("collecting", [kept.name]))
            upload.assert_not_called()
        self.assertIn("还能收 1", view.status.get())
        self.assertIn("本次没有发送任何附件", view.status.get())
        self.assertEqual(view.items[task]["ready"], 1)
        # Two selections for one slot are valid when one is an exact
        # replay. Never deduplicate by display name or skip the real proof.
        with patch.object(api, "request", wraps=api.request) as requests, \
                patch("tkinter.filedialog.askopenfilenames", return_value=(str(kept), str(correct))):
            view.add_btn.invoke()
            wait_for(lambda: view.items[task]["state"] == "complete")
            posts = [c.args for c in requests.call_args_list if len(c.args) > 1]
            self.assertEqual([(url, p["filename"]) for url, p in posts],
                             [(api.path(task) + "/files", p.name) for p in (kept, correct)])
            self.assertEqual([p["event_id"] for _, p in posts], [f["event_id"] for f in api.task(task)["files"]])
        self.assertEqual([f["filename"] for f in api.task(task)["files"]], [kept.name, correct.name])
        self.assertEqual(len(api.tasks()), 1)
        model.assert_not_called()

    def test_changed_original_is_not_a_replay_when_reselecting_the_whole_batch(self):
        directory, api, view, model, wait_for = self.workbench()
        task = api.create(EVIDENCE_EXAMPLE, 2)["batch_id"]
        sibling = api.create(EVIDENCE_EXAMPLE, 2)["batch_id"]
        first, second = (directory / name for name in ("第一份.txt", "第二份.txt"))
        first.write_text("负责人：原记录", encoding="utf-8")
        second.write_text("负责人：正确第二份", encoding="utf-8")
        old = api.upload(task, first)["files"]
        view.refresh_btn.invoke()
        wait_for(lambda: task in view.items)
        view.tree.selection_set(task)
        view.win.update()
        draft = "下一批的要求还没写完"
        view.prompt.insert("1.0", draft)
        first.write_text("负责人：原路径、内容已修改", encoding="utf-8")
        with patch.object(api, "request", wraps=api.request) as requests, \
                patch("tkinter.filedialog.askopenfilenames", return_value=(str(first), str(second))):
            view.add_btn.invoke()
            wait_for(lambda: not view.busy)
            after = api.task(task)
            self.assertEqual((after["state"], after["files"]), ("collecting", old))
            self.assertFalse(any(len(call.args) > 1 for call in requests.call_args_list))
        self.assertIn("本次没有发送任何附件", view.status.get())
        self.assertIn("还能收 1", view.status.get())
        self.assertEqual(view.selected, task)
        # Correct by choosing only the missing original (no task recreated).
        with patch("tkinter.filedialog.askopenfilenames", return_value=(str(second),)):
            view.add_btn.invoke()
            wait_for(lambda: view.items[task]["state"] == "complete")
        final = api.task(task)
        self.assertEqual(final["files"][0], old[0])
        self.assertEqual([f["filename"] for f in final["files"]], [first.name, second.name])
        self.assertIn("正确第二份", view.output.get("1.0", "end-1c"))
        self.assertNotIn("内容已修改", view.output.get("1.0", "end-1c"))
        self.assertEqual(api.task(sibling)["files"], [])
        self.assertEqual(view.prompt.get("1.0", "end-1c"), draft)
        model.assert_not_called()

    def test_long_file_list_has_direct_keyboard_result_navigation(self):
        directory, api, view, model, wait_for = self.workbench()
        key = api.create(EVIDENCE_EXAMPLE, 8)["batch_id"]
        for i in range(8):
            path = directory / (f"合成资料{i:02d}" + "非常长的归档资料说明" * 6 + ".txt")
            path.write_text(f"负责人：合成人员 {i:02d}\n", encoding="utf-8")
            api.upload(key, path)
        collecting = api.create("尚未添加附件的合成任务", 1)["batch_id"]
        view.refresh_btn.invoke()
        wait_for(lambda: key in view.items and view.items[key]["state"] == "complete"
                 and collecting in view.items)
        view.tree.selection_set(key)
        view.win.geometry("700x500")
        view.win.update()
        self.assertEqual(view.selected, key)
        self.assertEqual(view.items[key]["result"]["mode"], "literal-fields")
        body = view.output.get("1.0", "end-1c")
        header_line = body[:body.index("\n处理结果  · ") + 1].count("\n") + 1
        heading = f"{header_line}.0"
        self.assertIsNone(view.output.bbox(heading), "fixture must hide the result below wrapped names")
        jump = getattr(view, "jump_result_btn", None)
        self.assertIsNotNone(jump, "no direct navigation control above long file list")
        self.assertTrue(jump.winfo_ismapped())
        self.assertTrue(jump.instate(["!disabled"]))
        self.assertLessEqual(jump.winfo_rootx() + jump.winfo_width(),
                             view.win.winfo_rootx() + view.win.winfo_width())
        draft = "尚未提交的下一份草稿"
        view.prompt.insert("1.0", draft)
        before = api.tasks()
        with patch.object(api, "request", wraps=api.request) as requests:
            view.win.focus_force()
            jump.focus_set()
            view.win.update()
            self.assertIs(view.win.focus_get(), jump)
            jump.event_generate("<KeyPress-space>")
            jump.event_generate("<KeyRelease-space>")
            view.win.update()
            self.assertIs(view.win.focus_get(), view.output)
            self.assertEqual(view.output.index("insert"), heading)
            self.assertIsNotNone(view.output.bbox(heading))
            self.assertEqual(view.output.cget("state"), "disabled")
            self.assertEqual(view.output.get("1.0", "end-1c"), body)
            self.assertEqual(view.prompt.get("1.0", "end-1c"), draft)
            requests.assert_not_called()
            # The existing refresh path must not repaint or move the same result.
            # Tk lazily measures wrapped lines (so the fractional scrollbar
            # can change while nothing moves on screen). Assert the actual
            # visible first character and heading position, not that estimate.
            view.win.update_idletasks()
            read_at = (view.output.index("@0,0"), view.output.bbox(heading))
            view.refresh_btn.invoke()
            wait_for(lambda: not view.busy)
            self.assertEqual((view.output.index("@0,0"), view.output.bbox(heading)), read_at)
            self.assertEqual(view.output.index("insert"), heading)
            self.assertIs(view.win.focus_get(), view.output)
            self.assertEqual([call.args for call in requests.call_args_list],
                             [("/api/config",), ("/api/tasks",)])
            self.assertTrue(all(not call.kwargs for call in requests.call_args_list))
            view.tree.selection_set(collecting)
            view.win.update()
            self.assertEqual(view.selected, collecting)
            self.assertTrue(jump.instate(["disabled"]))
            self.assertNotIn("合成人员", view.output.get("1.0", "end-1c"))
        self.assertEqual(api.tasks(), before)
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
                view.prompt.insert("1.0", "下一项")
                view.prompt.edit_separator()
                view.prompt.insert("end-1c", "还没写完")
                view.count.delete(0, "end")
                view.count.insert(0, "2")
                view.text_only.set(True)
                view.toggle_mode()
            finally:
                release.set()
            wait_for(lambda: not view.busy)
            create.assert_called_once_with("先处理三份原件", 3)
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一项还没写完")
        # An unrelated late receipt must not reset this newer draft's undo history.
        view.prompt.event_generate("<<Undo>>")
        view.win.update()
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "下一项")
        view.prompt.event_generate("<<Redo>>")
        view.win.update()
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

    def test_create_receipt_cannot_clear_new_same_value_draft(self):
        # Success belongs to the submission, not to any later draft that
        # happens to have the same text, expected count and task mode.
        from contextlib import closing
        import sqlite3
        folder, api, view, model, wait_for = self.workbench()
        text = "逐批核对同名原件\n只归档，不发送。"
        view.prompt.insert("1.0", text)
        view.count.insert(0, "2")
        view.win.clipboard_clear()
        view.win.clipboard_append(text)
        original = api.create
        def stored():
            with closing(sqlite3.connect((folder / "tasks.db").as_uri() + "?mode=ro", uri=True)) as con:
                return con.execute("SELECT b.id,b.instruction,b.expected FROM batches b JOIN workbench_tasks t ON t.id=b.id").fetchall()

        for index, edit in enumerate(("prompt", "count", "mode"), 1):
            committed, release = Event(), Event()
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
                    if edit == "prompt":
                        view.prompt.delete("1.0", "end")
                        view.prompt.event_generate("<<Paste>>")
                        view.win.update()
                    elif edit == "count":
                        view.count.delete(0, "end")
                        view.count.insert(0, "2")
                    else:
                        box, = (w for w in view.prompt.master.winfo_children()
                                if w.winfo_class() == "TCheckbutton")
                        box.invoke()
                        box.invoke()
                    self.assertEqual(view.prompt.get("1.0", "end-1c"), text)
                    self.assertEqual(view.count.get(), "2")
                    self.assertFalse(view.text_only.get())
                finally:
                    release.set()
                wait_for(lambda: not view.busy)
                create.assert_called_once_with(text, 2)
            rows = stored()
            self.assertEqual(len(rows), index, "edits must not auto-create another task")
            self.assertTrue(all(row[1:] == (text, 2) for row in rows))
            self.assertEqual(view.prompt.get("1.0", "end-1c"), text,
                             "receipt erased a new identical draft")
            self.assertEqual(view.count.get(), "2")
            self.assertIn("尚未提交", view.status.get())
        view.new_btn.invoke()
        wait_for(lambda: not view.busy)
        rows = stored()
        self.assertEqual(len({row[0] for row in rows}), 4)
        self.assertEqual(view.prompt.get("1.0", "end-1c"), "")
        self.assertEqual(view.count.get(), "")
        model.assert_not_called()

    def test_mixed_originals_locate_verified_word_paragraph_without_reread(self):
        import tkinter as tk
        from tkinter import ttk
        from evidence.office.docx_fixture import document
        from evidence.office.xlsx_fixture import synthetic_workbook
        from server import Workbench

        directory, api, view, model, wait_for = self.workbench()
        paragraphs = ["合成段落 " + str(i) for i in range(1, 77)]
        paragraphs[0] = "正文第 70 段：这是字面内容，不是段落定位依据。"
        paragraphs[48] = ""
        paragraphs[69] = "正确原件：南厅🙂"
        originals = (("说明.docx", document(*paragraphs)),
                     ("汇总.xlsx", synthetic_workbook(flat=True)),
                     ("记录.txt", "记录：只读".encode()),
                     ("说明.docx", document("另一原件：北厅")))
        paths = []
        for n, (name, data) in enumerate(originals):
            folder = directory / str(n)
            folder.mkdir()
            path = folder / name
            path.write_bytes(data)
            paths.append(str(path))
        view.count.insert(0, "4")
        view.prompt.insert("1.0", "核对这批附件")
        view.new_btn.invoke()
        wait_for(lambda: view.selected is not None)
        task = view.selected
        with patch("tkinter.filedialog.askopenfilenames", return_value=paths):
            view.add_btn.invoke()
        wait_for(lambda: view.items[task]["state"] == "complete")
        before = api.task(task)
        def popups():
            return [w for w in view.win.winfo_children() if isinstance(w, tk.Toplevel)]
        def inside(widget):
            for child in widget.winfo_children():
                yield child
                yield from inside(child)
        def select(n):
            view.source_selection.current(n)
            view.source_selection.event_generate("<<ComboboxSelected>>")
            view.win.update()

        with patch.object(api, "request", wraps=api.request) as calls:
            select(0)
            view.source_btn.invoke()
            wait_for(lambda: bool(popups()))
            popup, = popups()
            children = list(inside(popup))
            self.assertIn("Word 正文段号", [w.cget("text") for w in children if isinstance(w, ttk.Label)])
            entry, = [w for w in children if isinstance(w, ttk.Entry)]
            jump, = [w for w in children if isinstance(w, ttk.Button) and w.cget("text") == "跳到段"]
            text, = [w for w in children if isinstance(w, tk.Text)]
            for n in (70, 49, 1):
                entry.delete(0, "end")
                entry.insert(0, str(n))
                jump.invoke()
                view.win.update()
                span = text.tag_ranges("source_line")
                self.assertEqual(text.get(*span), f"正文第 {n} 段：" + paragraphs[n - 1])
                self.assertIsNotNone(text.dlineinfo(span[0]))
            feedback, = [w for w in children if isinstance(w, ttk.Label) and w.cget("textvariable")]
            def message():
                return popup.getvar(str(feedback.cget("textvariable")))

            # A typo in the same verified Word original must not replace or
            # erase its real locator, even when the paragraph mentions another number.
            last_range = tuple(map(str, span))
            for raw, error in (("0", "请输入有效的正文段号。"), ("７０", "请输入有效的正文段号。"),
                               ("77", "Word 正文只有 76 段。")):
                entry.delete(0, "end")
                entry.insert(0, raw)
                jump.invoke()
                marked = text.tag_ranges("source_line")
                self.assertEqual(message(), error)
                self.assertEqual(tuple(map(str, marked)), last_range)
                self.assertEqual(text.get(*marked), "正文第 1 段：" + paragraphs[0])
            entry.delete(0, "end")
            entry.insert(0, "70")
            jump.invoke()
            view.win.update()
            corrected = text.tag_ranges("source_line")
            self.assertEqual(text.get(*corrected), "正文第 70 段：" + paragraphs[69])
            self.assertEqual(message(), "已定位到 Word 正文第 70 段。")
            self.assertIsNotNone(text.dlineinfo(corrected[0]))

            # A different source epoch is never a harmless typo, even after
            # switching back to the same named/numbered slot.
            select(3)
            select(0)
            for raw in ("0", "70"):
                entry.delete(0, "end")
                entry.insert(0, raw)
                jump.invoke()
                self.assertFalse(text.tag_ranges("source_line"), "even an ABA cannot revive an old locator")
                self.assertEqual(message(), "已切换附件或任务，请重新打开原文。")
            popup.destroy()
            self.assertEqual([c.args for c in calls.call_args_list if c.kwargs.get("source_preview")],
                             [(api.path(task) + "/sources/0", {})])

            # Have the genuine HTTP route return the other same-name original's
            # real parser receipt. No wrong original text may enter a viewer.
            checked = Workbench.preview_desktop_source
            with patch.object(Workbench, "preview_desktop_source",
                              lambda wb, key, idx: checked(wb, key, 3)):
                view.source_btn.invoke()
                wait_for(lambda: "未显示原文" in view.status.get() or bool(popups()))
                self.assertFalse(popups())
                self.assertIn("未显示原文", view.status.get())
            select(3)
            view.source_btn.invoke()
            wait_for(lambda: bool(popups()))
            other, = popups()
            contents, = [w for w in inside(other) if isinstance(w, tk.Text)]
            self.assertEqual(contents.get("1.0", "end-1c"), "正文第 1 段：另一原件：北厅")
            other.destroy()
            self.assertEqual([c.args for c in calls.call_args_list if len(c.args) > 1],
                             [(api.path(task) + f"/sources/{slot}", {}) for slot in (0, 0, 3)])
        self.assertEqual(api.task(task), before)
        model.assert_not_called()
