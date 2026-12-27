"""Real private native memory mutation uncertainty and recovery across loopback SQLite."""
from contextlib import ExitStack, closing
import gc
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import assistant_desktop as native
from assistant_store import memory_match
from evidence.desktop import test_ordinary_memory_native as fixtures
from test_task_alerts import running_service

BASE, MEMORY = native.BASE, native.BASE + "/memory"
OLD = "相同的原始记忆正文"
NEW = "本次输入的修改；不应丢失或重复保存"


class LostMemoryAPI(native.AssistantAPI):
    def __init__(self, port):
        super().__init__(port)
        self.fault = self.read_fault = None
        self.switch_write_to = self.switch_read_to = None
        self.hold_overview = False
        self.overview_held, self.release_overview = Event(), Event()
        self.saved, self.release = Event(), Event()
        self.hold = False
        self.writes, self.reads = [], []

    def request(self, path, data=None, *, source_preview=False):
        change = path == MEMORY and data is not None and "id" in data
        if change:
            if self.switch_write_to is not None:
                self.port = self.switch_write_to
            self.writes.append(data.copy())
            if self.fault == "before":
                raise native.ClientError("合成：未送达")
        if path.startswith(MEMORY + "/") and data is None:
            if self.switch_read_to is not None:
                self.port = self.switch_read_to
            self.reads.append(path)
        result = super().request(path, data, source_preview=source_preview)
        if path == BASE and data is None and self.hold_overview:
            self.hold_overview = False
            self.overview_held.set()
            if not self.release_overview.wait(8):
                raise AssertionError("held post-decision overview not released")
        if path.startswith(MEMORY + "/") and data is None and self.read_fault:
            return {**result, "text": "wrong exact read"}
        if change:
            if self.hold:
                self.saved.set()
                if not self.release.wait(8):
                    raise AssertionError("held memory reply not released")
            if self.fault == "lost":
                raise native.ClientError("合成：已保存但回执丢失")
            if self.fault == "wrong-stamp":
                return {**result, "created_at": "2001-01-01T00:00:00.000000+00:00"}
        return result


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "actual Linux Tk dialogs required")
class NativeMemoryChangeReceipt(TestCase):
    edit_dialog = fixtures.OrdinaryMemoryNative.edit_dialog
    delete_dialog = fixtures.OrdinaryMemoryNative.delete_dialog
    click = fixtures.OrdinaryMemoryNative.click
    open_panel = fixtures.OrdinaryMemoryNative.open_panel

    def setUp(self):
        import tkinter as tk
        resources = self.enterContext(ExitStack())
        self._workers = []
        self.app = None
        self.root = tk.Tk()
        self.addCleanup(self.close)
        resources.enter_context(patch.object(native, "threading", SimpleNamespace(Thread=self.thread)))
        self.db = Path(resources.enter_context(TemporaryDirectory())) / "memory.sqlite"
        self.model = resources.enter_context(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.service = resources.enter_context(ExitStack())
        self.port = self.service.enter_context(running_service(self.db))
        self.control, self.api = native.AssistantAPI(self.port), LostMemoryAPI(self.port)
        self.epoch = self.control.request(BASE)["memory_create_epoch"]
        self.first, self.second = [self.control.request(BASE + "/threads", {"title": "同名对话"})["id"] for _ in range(2)]
        self.sibling, self.target = [self.control.request(MEMORY, {"text": OLD}) for _ in range(2)]
        self.app = native.AssistantWindow(self.root, self.api)
        self.pump(lambda: self.app.chat_id == self.second and not self.app.active)
        self.open_panel(self.app)
        self.assertEqual(self.app.selected_record("memory"), self.target)

    def thread(self, *args, **kwargs):
        worker = Thread(*args, **kwargs)
        self._workers.append(worker)
        return worker

    def close(self):
        if self.app is not None:
            self.api.release.set()
            self.api.release_overview.set()
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)
        for worker in self._workers:
            worker.join(10)
            self.assertFalse(worker.is_alive())
        if self.app is not None:
            self.app._detach_memory_search()
        self.root.destroy()
        self.root = self.app = None
        gc.collect()

    def pump(self, condition):
        until = monotonic() + 8
        while monotonic() < until:
            self.root.update()
            if condition():
                return
            sleep(.01)
        self.fail(self.app.status.get())

    def rows(self):
        with closing(sqlite3.connect(self.db)) as db:
            return dict(db.execute("SELECT id,text FROM assistant_memory"))

    def select(self, ident):
        box = self.app.panels["memory"][2]
        i, = [i for i, row in enumerate(self.app._memory_rows) if row["id"] == ident]
        box.selection_clear(0, "end")
        box.selection_set(i)
        box.event_generate("<<ListboxSelect>>")
        self.root.update()
        self.assertEqual(self.app.selected_record("memory")["id"], ident)

    def test_lost_edit_locks_original_and_preserves_current_draft_after_refresh(self):
        self.api.fault = "lost"
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.rows(), {self.target["id"]: NEW, self.sibling["id"]: OLD})
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._memory_buttons),
                        "lost committed mutation must not enable another operation on old record")
        self.app.refresh()
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.app.selected_record("memory")["text"], NEW)
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._memory_buttons))
        self.select(self.sibling["id"])
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.select(self.target["id"])
        self.app.tabs.select(self.app.chat_tab)
        self.app.compose.insert("1.0", "本机当前未发草稿")
        self.root.focus_force()
        self.app.compose.focus_set()
        self.root.update()
        self.app.refresh(explicit=True)
        self.pump(lambda: not self.app.active)
        self.assertIs(self.root.focus_get(), self.app.compose)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "本机当前未发草稿")
        self.open_panel(self.app)
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.api.reads, [MEMORY + "/" + self.target["id"] + "/epoch/" + self.epoch])
        self.model.assert_not_called()

    def test_lost_delete_missing_current_row_does_not_replay_or_delete_sibling(self):
        self.api.fault = "lost"
        self.delete_dialog(self.app, "yes")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.rows(), {self.sibling["id"]: OLD})
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._memory_buttons))
        self.app.refresh(explicit=True)
        self.pump(lambda: not self.app.active)
        self.assertIsNone(self.app.selected_record("memory"))
        self.select(self.sibling["id"])
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.assertEqual(self.api.writes, [{"id": self.target["id"], "delete": True,
                                           "if_match": memory_match(self.target["id"], OLD), "epoch": self.epoch}])
        self.model.assert_not_called()


    def test_unsent_edit_text_survives_bad_exact_read_then_review_and_new_explicit_edit(self):
        self.api.fault = "before"
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.rows(), {self.target["id"]: OLD, self.sibling["id"]: OLD})
        notice = self.app._memory_change_notice
        self.assertTrue(notice.winfo_viewable())
        self.api.read_fault = True
        self.app.refresh(explicit=True)
        self.pump(lambda: not self.app.active)
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._memory_buttons))
        self.api.read_fault = self.api.fault = None

        # Open the actual dialog and verify the exact unsent text remains
        # readable/copyable even though the original row still shows OLD.
        seen = []
        def descendants(w):
            for item in w.winfo_children():
                yield item
                yield from descendants(item)
        def review():
            dialogs = [w for w in self.root.winfo_children()
                       if w.winfo_class() == "Toplevel" and w.title() == "核对记忆修改"]
            if not dialogs:
                self.root.after(5, review)
                return
            dialog, = dialogs
            text, = [w for w in descendants(dialog) if w.winfo_class() == "Text"]
            seen.append(text.get("1.0", "end-1c"))
            self.click(dialog, "仅刷新核对")
        def timeout():
            for w in self.root.winfo_children():
                if w.winfo_class() == "Toplevel":
                    w.destroy()
        alarm = self.root.after(2500, timeout)
        try:
            self.root.after(5, review)
            notice.invoke()
        finally:
            self.root.after_cancel(alarm)
        self.assertEqual(len(seen), 1)
        self.assertIn(NEW, seen[0])
        self.assertIn(self.target["id"], seen[0])
        self.pump(lambda: not self.app.active)
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.assertEqual(self.api.reads, [MEMORY + "/" + self.target["id"] + "/epoch/" + self.epoch] * 2)
        self.assertEqual(len(self.api.writes), 1)
        self.assertTrue(notice.winfo_viewable(), "unapplied input must remain accessible after checking")
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.rows(), {self.target["id"]: NEW, self.sibling["id"]: OLD})
        self.assertFalse(notice.winfo_viewable())
        self.assertEqual(len(self.api.writes), 2)  # two separate owner-confirmed edits
        self.model.assert_not_called()

    def test_wrong_late_edit_stamp_and_two_conversation_drafts(self):
        self.api.hold = True
        self.api.fault = "wrong-stamp"
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(self.api.saved.is_set)
        self.control.request(MEMORY, {"id": self.target["id"], "text": "另一端重新修改",
                                      "if_match": memory_match(self.target["id"], NEW)})
        self.app.refresh()
        self.pump(lambda: "snapshot" not in self.app.active)
        self.app.tabs.select(self.app.chat_tab)
        self.app.compose.insert("1.0", "甲会话未提交草稿")
        self.app.activate(self.first)
        self.pump(lambda: self.app.chat_id == self.first and not (self.app.active - {"change-memory"}))
        self.app.compose.insert("1.0", "乙会话未提交草稿")
        self.root.focus_force()
        self.app.compose.focus_set()
        self.root.update()
        self.api.release.set()
        self.pump(lambda: not self.app.active)
        self.assertIs(self.root.focus_get(), self.app.compose)
        self.assertEqual(self.app.tabs.select(), str(self.app.chat_tab))
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "乙会话未提交草稿")
        self.app.activate(self.second)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.app.compose.get("1.0", "end-1c"), "甲会话未提交草稿")
        self.open_panel(self.app)
        self.assertEqual(self.app.selected_record("memory")["text"], "另一端重新修改")
        self.assertTrue(all(b.instate(["disabled"]) for b in self.app._memory_buttons))
        self.app.refresh(explicit=True)
        self.pump(lambda: not self.app.active)
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.assertEqual(self.app.selected_record("memory")["text"], "另一端重新修改")
        self.assertEqual(self.rows(), {self.target["id"]: "另一端重新修改", self.sibling["id"]: OLD})
        self.assertEqual(len(self.api.writes), 1)
        self.model.assert_not_called()


    def test_cold_reopen_after_lost_delete_never_replays_and_keeps_exact_sibling(self):
        import tkinter as tk
        self.api.fault = "lost"
        self.delete_dialog(self.app, "yes")
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.rows(), {self.sibling["id"]: OLD})
        self.assertEqual(len(self.api.writes), 1)
        self.close()
        self.service.close()
        self.port = self.service.enter_context(running_service(self.db))
        self.api = LostMemoryAPI(self.port)
        self.root = tk.Tk()
        self.app = native.AssistantWindow(self.root, self.api)
        self.pump(lambda: self.app.chat_id == self.second and not self.app.active)
        self.open_panel(self.app)
        self.assertEqual(self.app.selected_record("memory"), self.sibling)
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons))
        self.assertEqual(self.rows(), {self.sibling["id"]: OLD})
        self.assertEqual(self.api.writes, [])
        self.model.assert_not_called()

    def replacement(self, text=OLD):
        path = self.db.with_name("replacement.sqlite")
        port = self.service.enter_context(running_service(path))
        api = native.AssistantAPI(port)
        epoch = api.request(BASE)["memory_create_epoch"]
        self.assertNotEqual(epoch, self.epoch)
        seed = api.request(MEMORY, {"text": text})
        # Restore the exact reviewed row into an independent synthetic DB.
        # No service authority or ID migration occurs merely because they match.
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE assistant_memory SET id=?,created_at=? WHERE id=?",
                       (self.target["id"], self.target["created_at"], seed["id"]))
            db.commit()
        actual = api.request(BASE)["memory"]
        self.assertEqual(actual, [{**self.target, "text": text}])
        return port, api, epoch

    def observe(self, port, epoch, *, busy=False):
        self.api.port = port
        self.app.refresh()
        self.pump(lambda: self.app.snapshot.get("memory_create_epoch") == epoch and
                  not (self.app.active - ({"change-memory"} if busy else set())))

    def test_replacement_at_edit_admission_cannot_modify_cloned_record(self):
        port, replacement, epoch = self.replacement()
        self.api.switch_write_to = port
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.assertEqual(replacement.request(BASE)["memory"], [self.target], "old confirmation edited another service")
        self.assertEqual(self.rows()[self.target["id"]], OLD)
        self.assertEqual(self.api.writes, [{"id":self.target["id"], "text":NEW, "epoch":self.epoch,
                                           "if_match": memory_match(self.target["id"], OLD)}])
        self.assertIn(NEW, self.app._retained_memory_edits.values())
        self.model.assert_not_called()

    def test_replacement_at_delete_admission_cannot_delete_cloned_record(self):
        port, replacement, epoch = self.replacement()
        self.api.switch_write_to = port
        self.delete_dialog(self.app, "yes")
        self.pump(lambda: not self.app.active)
        self.assertEqual(replacement.request(BASE)["memory"], [self.target], "old confirmation deleted another service")
        self.assertEqual(self.rows()[self.target["id"]], OLD)
        self.assertEqual(self.api.writes, [{"id":self.target["id"], "delete":True, "epoch":self.epoch,
                                           "if_match": memory_match(self.target["id"], OLD)}])
        self.model.assert_not_called()

    def test_replacement_observed_during_actual_edit_dialog_retains_input(self):
        port, replacement, epoch = self.replacement()
        seen, failures = [], []
        closed = False
        def fill():
            if closed:
                return
            dialogs = [w for w in self.root.winfo_children() if w.winfo_class() == "Toplevel" and w.title() == "编辑记忆"]
            if not dialogs:
                self.root.after(10, fill)
                return
            dialog, = dialogs
            try:
                seen.append(dialog.entry.get())
                dialog.entry.delete(0,"end")
                dialog.entry.insert(0,NEW)
                self.observe(port, epoch)
                self.assertEqual(dialog.entry.get(), NEW)
                dialog.ok()
            except Exception as exc:
                failures.append(exc)
                dialog.destroy()
        alarm = self.root.after(2500, lambda: [w.destroy() for w in self.root.winfo_children()
                    if w.winfo_class() == "Toplevel" and w.title() == "编辑记忆"])
        try:
            self.root.after(5, fill)
            self.click(self.app.panels["memory"][0], "编辑所选")
        finally:
            closed = True
            self.root.after_cancel(alarm)
        if failures:
            raise failures[0]
        self.assertEqual(seen, [OLD])
        self.pump(lambda: not self.app.active)
        self.assertEqual(replacement.request(BASE)["memory"], [self.target], "observed replacement inherited edited text")
        self.assertEqual(self.rows()[self.target["id"]], OLD)
        self.assertEqual(self.api.writes, [])
        self.assertIn(NEW, self.app._retained_memory_edits.values())
        self.model.assert_not_called()

    def test_late_old_delete_receipt_never_erases_current_restored_memory(self):
        port, replacement, epoch = self.replacement()
        self.api.hold = True
        self.delete_dialog(self.app, "yes")
        self.pump(self.api.saved.is_set)
        self.assertNotIn(self.target["id"], self.rows())
        self.observe(port, epoch, busy=True)
        self.api.hold_overview = True
        self.api.release.set()
        self.pump(self.api.overview_held.is_set)
        try:
            self.assertEqual(self.app.snapshot["memory"], [self.target], "late old deletion erased current visible row")
            self.assertEqual(replacement.request(BASE)["memory"], [self.target])
            self.assertNotIn("记忆已删除", self.app.status.get())
        finally:
            self.api.release_overview.set()
        self.pump(lambda: not self.app.active)
        self.assertEqual(len(self.api.writes), 1)
        self.model.assert_not_called()

    def test_replacement_exact_read_does_not_settle_or_discard_old_edit(self):
        port, replacement, epoch = self.replacement(NEW)
        self.api.fault = "lost"
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.assertIn(NEW, self.app._retained_memory_edits.values())
        self.assertEqual(self.rows()[self.target["id"]], NEW)
        self.api.switch_read_to = port
        self.app.refresh(explicit=True)
        self.pump(lambda: not self.app.active)
        self.assertEqual(self.api.reads, [MEMORY + "/" + self.target["id"] + "/epoch/" + self.epoch])
        self.assertIn(NEW, self.app._retained_memory_edits.values(), "replacement read falsely settled old edit")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(replacement.request(BASE)["memory"], [{**self.target,"text":NEW}])
        self.model.assert_not_called()

    def test_old_unknown_does_not_quarantine_new_service_record(self):
        port, replacement, epoch = self.replacement()
        self.api.fault = "before"
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value=NEW)
        self.pump(lambda: not self.app.active)
        self.observe(port, epoch)
        self.assertIsNone(self.app.selected_record("memory"))
        self.select(self.target["id"])
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app._memory_buttons), "old quarantine blocked new choice")
        self.assertIn(NEW, self.app._retained_memory_edits.values())
        self.assertEqual(replacement.request(BASE)["memory"], [self.target])
        self.assertEqual(self.rows()[self.target["id"]], OLD)
        self.assertEqual(len(self.api.writes), 1)
        # The newly chosen local record can be explicitly edited; its success
        # must not clear the other service's retained text even with equal ID.
        self.api.fault = None
        self.edit_dialog(self.app, "编辑所选", title="编辑记忆", default=OLD, value="新服务独立输入")
        self.pump(lambda: not self.app.active)
        self.assertEqual(replacement.request(BASE)["memory"], [{**self.target,"text":"新服务独立输入"}])
        self.assertEqual(self.api.writes[-1], {"id":self.target["id"],"text":"新服务独立输入",
                         "epoch":epoch,"if_match":memory_match(self.target["id"],OLD)})
        self.assertEqual(len(self.api.writes), 2)
        self.assertEqual(self.rows()[self.target["id"]], OLD)
        self.assertIn(NEW, self.app._retained_memory_edits.values())
        self.assertTrue(self.app._memory_change_notice.winfo_viewable())
        self.model.assert_not_called()
