"""Real Tk buttons + real temporary SQLite/loopback HTTP; Windows handles emulated on POSIX only."""
from contextlib import closing
import gc
import os
import sqlite3
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase, skipIf
from unittest.mock import patch

from assistant_desktop import AssistantAPI
import test_windows_selected_chat_recovery as core
from test_windows_ordinary_backup_chat_projection import _FIRST, _SECOND, _BODY
from windows_launcher import Backend
import windows_selected_chat_recovery_dialog as wizard


@skipIf(os.name == "nt", "isolated POSIX fixture; never operate on a real Windows profile")
class RecoveryButtons(TestCase):
    def setUp(self):
        self.fixture = core.NewWorkspaceRecovery()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = tk.Tk()
        self.ui = wizard.RecoveryWizard(self.root)
        self.errors = []
        self.root.report_callback_exception = lambda typ, exc, tb: self.errors.append(exc)
        self.addCleanup(self.cleanup)
        self.root.update()

    def cleanup(self):
        if self.ui.phase != "closed":
            self.root.destroy()
        self.ui.pool.shutdown(wait=True)
        self.root = self.ui = None
        gc.collect()
        self.assertEqual(self.errors, [])

    def button(self, label):
        target, = [b for b in self.ui.bar.winfo_children() if str(b["text"]) == label]
        return target

    def press(self, label):
        self.button(label).invoke()

    def wait_phase(self, phase):
        deadline = monotonic() + 6
        while self.ui.phase != phase and monotonic() < deadline and not self.errors:
            self.root.update()
            sleep(.003)
        self.assertEqual(self.ui.phase, phase)

    def inventory(self):
        self.ui.name.insert(0, self.fixture.src.name)
        self.press("查看这份备份的会话目录")
        self.wait_phase("select")
        self.assertEqual(self.ui.tree.selection(), ())

    def select(self, ident=_FIRST):
        self.ui.tree.selection_set(ident)
        self.press("选定这段聊天")

    def until_review(self):
        self.inventory()
        self.select()
        self.ui.name.insert(0, self.fixture.target.name)
        self.press("核对恢复内容")
        self.assertEqual(self.ui.phase, "review")

    def test_confirmed_exact_tk_selection_reopens_twice_in_offline_service(self):
        f = self.fixture
        before = f.stamp(f.main), f.stamp(f.live_marker)
        self.inventory()
        self.select(_SECOND)
        self.press("重选会话")
        self.assertEqual(self.ui.tree.selection(), ())
        self.press("选定这段聊天")
        self.assertEqual(self.ui.phase, "select")
        self.select(_FIRST)
        self.ui.name.insert(0, "recovered-discarded")
        self.press("核对恢复内容")
        self.press("修改名称")
        self.assertEqual(self.ui.name.get(), "")
        self.ui.name.insert(0, f.target.name)
        self.press("核对恢复内容")
        review = "\n".join(str(w.cget("text")) for w in self.ui.page.winfo_children()
                           if "text" in w.keys())
        self.assertIn(_FIRST, review)
        self.assertIn(f.target.name, review)
        self.assertNotIn(_SECOND, review)
        self.assertFalse(f.target.exists())
        self.press("确认创建这个新工作区")
        self.wait_phase("done")
        path = f.target / "assistant.sqlite"
        with closing(sqlite3.connect(path)) as db:
            self.assertTrue(core.recovery._empty(db, core.recovery._TABLES - core.recovery._CHAT))
        for _ in range(2):
            app = Backend(path, 0)
            try:
                api = AssistantAPI(app.start())
                overview = api.request("/api/assistant")
                self.assertFalse(overview["model_enabled"])
                self.assertEqual([t["id"] for t in overview["threads"]], [_FIRST])
                messages = api.request("/api/assistant/threads/" + _FIRST)["messages"]
                self.assertEqual([m["text"] for m in messages], [_BODY, "这是更晚插入的重复时间"])
            finally:
                app.close()
        self.assertEqual((f.stamp(f.main), f.stamp(f.live_marker)), before)
        self.assertFalse((f.vendor / "recovered-discarded").exists())

    def test_invalid_source_target_and_final_cancel_do_not_read_body_or_write(self):
        f = self.fixture
        with (patch.object(wizard, "catalog_selected_backup", wraps=wizard.catalog_selected_backup) as read,
              patch.object(wizard, "recover_selected_chat", side_effect=AssertionError("not confirmed")) as copy):
            self.ui.name.insert(0, "../backup-one")
            self.press("查看这份备份的会话目录")
            read.assert_not_called()
            self.ui.name.delete(0, "end")
            self.inventory()
            self.select()
            self.ui.name.insert(0, "recovered-one/../data")
            self.press("核对恢复内容")
            self.assertEqual(self.ui.phase, "destination")
            self.ui.name.delete(0, "end")
            self.ui.name.insert(0, f.target.name)
            self.press("核对恢复内容")
            self.press("取消")
            self.assertEqual(self.ui.phase, "closed")
            copy.assert_not_called()
            self.assertEqual({p.name for p in f.vendor.iterdir()}, {"data", "backup-one"})

    def test_source_changed_after_confirmation_page_no_auto_retry(self):
        f = self.fixture
        self.until_review()
        with closing(sqlite3.connect(f.main)) as db:
            db.execute("UPDATE assistant_threads SET title='changed' WHERE id=?", (_FIRST,))
            db.commit()
        before = f.stamp(f.main)
        with patch.object(wizard, "recover_selected_chat", wraps=wizard.recover_selected_chat) as copy:
            self.press("确认创建这个新工作区")
            self.wait_phase("uncertain")
            self.assertEqual(copy.call_count, 1)
            self.assertEqual([str(b["text"]) for b in self.ui.bar.winfo_children()], ["关闭"])
        self.assertEqual(f.stamp(f.main), before)
        self.assertFalse(f.target.exists())

    def test_final_click_does_not_overwrite_existing_destination(self):
        f = self.fixture
        self.until_review()
        f.target.mkdir(mode=0o700)
        marker = f.target / "already-here"
        marker.write_bytes(b"must stay")
        before = f.stamp(marker)
        self.press("确认创建这个新工作区")
        self.wait_phase("uncertain")
        self.assertEqual(f.stamp(marker), before)
        self.assertEqual(list(f.target.iterdir()), [marker])

    def test_close_while_read_drains_drops_all_rows_and_never_starts_copy(self):
        started, release = Event(), Event()
        def slow(*args, **kwargs):
            started.set()
            if not release.wait(4):
                raise TimeoutError()
            return self.fixture.page
        with (patch.object(wizard, "catalog_selected_backup", side_effect=slow),
              patch.object(wizard, "recover_selected_chat") as copy):
            self.ui.name.insert(0, self.fixture.src.name)
            self.press("查看这份备份的会话目录")
            try:
                self.assertTrue(started.wait(2))
                self.press("取消")
                self.assertEqual(self.ui.phase, "closed")
            finally:
                release.set()
            self.ui.pool.shutdown(wait=True)
            self.assertIsNone(self.ui.catalog)
            copy.assert_not_called()

    def test_close_during_confirmed_create_cannot_interrupt_or_repeat(self):
        self.until_review()
        started, release = Event(), Event()
        def delayed(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return core.recovery.recover_selected_chat(*args, **kwargs)
        with patch.object(wizard, "recover_selected_chat", side_effect=delayed) as copy:
            self.press("确认创建这个新工作区")
            try:
                self.assertTrue(started.wait(2))
                self.root.tk.call(self.root.protocol("WM_DELETE_WINDOW"))
                self.assertEqual(self.ui.phase, "writing")
                self.assertEqual(self.ui.bar.winfo_children(), [])
            finally:
                release.set()
            self.wait_phase("done")
            self.assertEqual(copy.call_count, 1)
            self.assertTrue(self.fixture.target.is_dir())

    def test_windows_only_entry_does_not_open_tk_on_other_platforms(self):
        with patch.object(tk, "Tk") as make, self.assertRaises(SystemExit):
            wizard.main()
        make.assert_not_called()
