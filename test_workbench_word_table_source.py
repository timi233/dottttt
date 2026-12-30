"""Explicit Word table review in the standalone desktop, across real HTTP and SQLite."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from desktop import Desktop
from test_native_chat_attachments import RecordingAPI
import test_native_word_table_source as fixtures
from test_task_alerts import running_service


@skipUnless(fixtures.DOCX_AVAILABLE and (os.getenv("DISPLAY") or sys.platform in ("darwin", "win32")),
            "native display and pinned stock Word fixture required")
class WorkbenchWordTableSource(TestCase):
    originals = fixtures.NativeWordTableSource.originals
    submit = fixtures.NativeWordTableSource.submit

    def setUp(self):
        import tkinter as tk
        self.addCleanup(gc.collect)
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.home / "tasks.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.addCleanup(self.model.assert_not_called)
        self.root = tk.Tk()
        self.view = None
        self.addCleanup(self.close)

    def close(self):
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        self.root.destroy()
        self.root = self.view = None
        gc.collect()

    def pump(self, condition):
        end = monotonic() + 10
        while monotonic() < end:
            self.root.update()
            if condition():
                return
            sleep(.015)
        self.fail(self.view.status.get() if self.view else "task not ready")

    def batch(self, control, first, second):
        thread = control.request(BASE + "/threads", {"title": "同名任务"})["id"]
        task = self.submit(control, thread, (first[0], first[1], second[1]))
        self.pump(lambda: control.task(task)["state"] == "complete")
        return task

    def setup_tasks(self, *, other=False):
        first = self.originals(self.home)
        second = self.home / "另一个目录"
        second.mkdir()
        alternate = self.originals(second, value="KEEP-902")
        with running_service(self.db) as port:
            control = AssistantAPI(port)
            task = self.batch(control, first, alternate)
            neighbor = self.batch(control, alternate, first) if other else None
        # Cold service restart: use the workbench's ordinary listing and selected task,
        # not an old conversation card or an in-memory file handle.
        api = RecordingAPI(self.enterContext(running_service(self.db)))
        self.view = Desktop(self.root, api)
        self.pump(lambda: task in self.view.items and not self.view.busy)
        self.pick_task(task)
        self.view.prompt.insert("1.0", "此草稿不能受原文检查影响")
        return task, neighbor, api

    def pick_task(self, task):
        self.view.tree.selection_set(task)
        self.pump(lambda: self.view.selected == task)

    def pick_file(self, index):
        self.view.source_selection.current(index)
        self.view.source_selection.event_generate("<<ComboboxSelected>>")
        self.root.update()

    def output(self):
        return self.view.output.get("1.0", "end-1c")

    def open(self):
        self.view.source_btn.invoke()
        self.pump(lambda: not self.view.busy)

    def test_cold_same_name_slots_and_focus(self):
        task, _, api = self.setup_tasks()
        self.pick_file(2)
        self.assertEqual(api.writes, [])
        self.assertTrue(self.view.jump_result_btn.instate(["!disabled"]))
        self.root.focus_force()
        self.view.prompt.focus_set()
        self.root.update()
        self.open()
        self.assertIn("仅显示本次核对字段", self.output(), self.view.status.get())
        self.assertTrue(self.view.jump_result_btn.instate(["disabled"]))
        displayed_source = self.output()
        self.view.jump_result_btn.invoke()
        self.assertEqual(self.output(), displayed_source)
        for literal in ("附件 3 · 清单.docx", fixtures.WHERE, "值：KEEP-902", fixtures.FIELD):
            self.assertIn(literal, self.output())
        for forbidden in ("不得泄露", "本项未引用", fixtures.VALUE):
            self.assertNotIn(forbidden, self.output())
        self.assertIs(self.root.focus_get(), self.view.prompt)
        self.assertEqual(self.view.prompt.get("1.0", "end-1c"), "此草稿不能受原文检查影响")
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)])
        self.pick_file(1)
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.assertTrue(self.view.jump_result_btn.instate(["!disabled"]))
        self.assertEqual(len(api.writes), 1)
        self.open()
        self.assertIn("附件 2 · 清单.docx", self.output())
        self.assertIn("值：" + fixtures.VALUE, self.output())
        self.assertNotIn("KEEP-902", self.output())
        self.open()  # explicit return; no further source request
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.assertTrue(self.view.jump_result_btn.instate(["!disabled"]))
        self.assertEqual(api.writes[-1], (f"/api/tasks/{task}/sources/1", {}, True))
        self.assertEqual(len(api.writes), 2)

    def test_explicit_row_return_restores_the_same_report_excerpt_only(self):
        task, neighbor, api = self.setup_tasks(other=True)
        self.root.geometry("700x500")
        self.pick_file(2)
        reader = self.view.output
        doc = self.output()
        at = reader.search("KEEP-902", "end-1c", backwards=True, stopindex="1.0")
        self.assertTrue(at)
        reader.focus_force()
        reader.mark_set("insert", at + "+4c")
        reader.see("insert")
        self.root.update()
        for _ in range(2):
            reader.event_generate("<Shift-Left>")
        self.root.update()
        def position():
            return (reader.index("insert"), tuple(map(str, reader.tag_ranges("sel"))),
                    reader.index("@0,0"))
        before = position()
        self.assertEqual(reader.get(*before[1]), "EP")
        self.assertNotEqual(before[2], "1.0")
        self.view.source_btn.focus_set()
        self.open()
        self.assertIn("值：KEEP-902", self.output())
        self.assertIn("仅显示本次核对字段", self.output())
        self.open()  # Explicitly return to this very report: not a new read.
        self.assertEqual(self.output(), doc)
        self.assertEqual(position(), before)
        self.assertIs(self.root.focus_get(), self.view.source_btn)
        reader.focus_set()
        self.root.update()
        reader.event_generate("<Shift-Right>")
        self.assertEqual(reader.get(*reader.tag_ranges("sel")), "P")
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)])
        # No returning to the old position after leaving the cited view for
        # another task, even when it has the same instruction and filenames.
        self.open()
        self.pick_task(neighbor)
        self.assertEqual(position()[:2], ("1.0", ()))
        self.pick_task(task)
        self.assertEqual(position()[:2], ("1.0", ()))
        self.assertEqual(self.view.prompt.get("1.0", "end-1c"), "此草稿不能受原文检查影响")
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)] * 2)

    def test_late_reply_after_same_title_round_trip_and_corrupt_sibling(self):
        task, neighbor, api = self.setup_tasks(other=True)
        self.pick_file(1)
        entered, release = Event(), Event()
        original = api.request
        def slow(path, data=None, **kw):
            record = original(path, data, **kw)
            if path.endswith("/sources/1"):
                entered.set()
                if not release.wait(10):
                    raise AssertionError("reply not released")
            return record
        with patch.object(api, "request", new=slow):
            self.view.source_btn.invoke()
            try:
                self.pump(entered.is_set)
                self.pick_task(neighbor)
                self.pick_task(task)
                self.pick_file(1)
            finally:
                release.set()
            self.pump(lambda: not self.view.busy)
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.open()
        self.assertIn("仅显示本次核对字段", self.output())
        with closing(sqlite3.connect(self.db)) as changed:
            changed.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                            (b"changed", task, "清单.txt"))
            changed.commit()
        self.view.refresh_btn.invoke()
        self.pump(lambda: not self.view.busy and self.view.items[task]["state"] == "failed")
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.assertNotIn(fixtures.VALUE, self.output())
        self.assertFalse(self.view.source_btn.winfo_viewable())
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/1", {}, True)] * 2)
        self.assertEqual(len(api.tasks()), 2)

    def test_wrong_slot_locator_row_or_value_never_rendered(self):
        task, _, api = self.setup_tasks()
        self.pick_file(2)
        original = api.request
        for bad in ("attachment", "row", "sha256", "task_id", "value"):
            def wrong(path, data=None, **kw):
                record = original(path, data, **kw)
                if path.endswith("/sources/2"):
                    proof = record["word_table_locator"]
                    if bad == "value":
                        record["value"] = "WRONG-RESPONSE"
                        record["text"] = record["text"].replace("KEEP-902", "WRONG-RESPONSE")
                    else:
                        proof[bad] = {"attachment": 2, "row": True, "sha256": "c"*64,
                                      "task_id": "b"*32}[bad]
                return record
            with self.subTest(bad=bad), patch.object(api, "request", new=wrong):
                self.open()
                self.assertNotIn("仅显示本次核对字段", self.output())
                self.assertNotIn("WRONG-RESPONSE", self.output())
                self.assertIn("未显示原文", self.view.status.get())
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)] * 5)

    @skipUnless(sys.platform == "linux" and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD")
                and os.getenv("DISPLAY") in (":321", "127.0.0.1:321") and os.getenv("HOME") == "/tmp/home",
                "authenticated private X11 keyboard required")
    def test_keyboard_select_open_and_return_without_reread(self):
        from evidence.browser.measure_offline_first_turn_webkit import private_display
        from evidence.desktop.check_native_long_proposal_layout import press
        private_display()
        task, _, api = self.setup_tasks()
        self.root.geometry("650x480")
        self.pick_file(2)
        self.root.focus_force()
        self.view.source_selection.focus_set()
        self.root.update()
        press(self.root, 0xff09)
        self.assertIs(self.root.focus_get(), self.view.source_btn)
        press(self.root, ord(" "))
        self.pump(lambda: not self.view.busy)
        self.assertIn("值：KEEP-902", self.output())
        self.assertIs(self.root.focus_get(), self.view.source_btn)
        press(self.root, ord(" "))
        self.pump(lambda: not self.view.busy)
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.assertIs(self.root.focus_get(), self.view.source_btn)
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/2", {}, True)])

    def test_mid_read_change_refuses_real_previously_verified_reply(self):
        task, _, api = self.setup_tasks()
        original = api.request
        self.pick_file(1)

        def read(path, data=None, **kw):
            record = original(path, data, **kw)
            if path.endswith("/sources/1"):
                self.assertEqual(record["kind"], "word_table")
                with closing(sqlite3.connect(self.db)) as changed:
                    changed.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                    (b"changed between receipt and render", task, "清单.txt"))
                    changed.commit()
            return record

        with patch.object(api, "request", new=read):
            self.open()
        self.assertNotIn("仅显示本次核对字段", self.output())
        self.assertIn("未显示原文", self.view.status.get())
        self.assertEqual(self.view.items[task]["state"], "failed")
        self.assertNotIn(fixtures.VALUE, self.output())
        self.assertFalse(self.view.source_btn.winfo_viewable())
        self.assertEqual(api.writes, [(f"/api/tasks/{task}/sources/1", {}, True)])
