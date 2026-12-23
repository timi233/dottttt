"""Standalone Tk ownership; real stdlib worker, synthetic readers, no local backups."""
import subprocess
import sys
from threading import Event, Thread, current_thread
from time import monotonic, sleep
import tkinter as tk
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop.test_ordinary_backup_chat_flow import A, B, page, projection
import windows_ordinary_backup_chat_flow as flow
import windows_ordinary_backup_preview_session as sessions


class StandalonePreviewSession(TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.parent_open = True
        self.addCleanup(self.destroy_root)
        self.draft = tk.Entry(self.root)
        self.draft.pack()
        self.draft.insert(0, "这是一份未提交的草稿")
        self.root.update()
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args[0])
        self.calls = []
        self.started, self.release, self.expired = Event(), Event(), Event()

    def destroy_root(self):
        if self.parent_open:
            self.parent_open = False
            self.root.destroy()

    def wait(self, predicate, *, pump=True):
        end = monotonic() + 2
        while monotonic() < end:
            if pump:
                self.root.update()
            if predicate():
                return
            sleep(.003)
        self.fail("expected preview lifetime transition did not arrive")

    def record(self, key, confirmed):
        self.calls.append((key, current_thread(), confirmed))

    def hold(self):
        self.started.set()
        if not self.release.wait(4):  # guard only; close must return before release
            self.expired.set()

    def session(self, *, hold_catalog=False, hold_chat=False):
        def catalog(leaf, *, confirmed):
            self.record(("catalog", leaf), confirmed)
            if hold_catalog:
                self.hold()
            return page(leaf)

        def chat(catalog, ident, *, confirmed):
            self.record(("chat", catalog._binding.leaf, ident), confirmed)
            if hold_chat:
                self.hold()
            return projection(ident, f"只读消息 {ident}")

        s = sessions.BackupPreviewSession(self.root, "backup-a", confirmed=True,
                                          catalog_reader=catalog, chat_reader=chat)
        def cleanup():
            self.release.set()
            if self.parent_open:
                s.close()
            self.wait(s.closed_and_stopped, pump=False)
        self.addCleanup(cleanup)
        return s

    def test_scope_is_checked_before_creating_even_an_idle_executor_or_window(self):
        children = self.root.winfo_children()
        with patch.object(sessions, "_ReadPool", side_effect=AssertionError("must not create pool")):
            for leaf, ok, reader in (("backup-a", 1, page), ("backup-a", False, page),
                                     ("../backup-a", True, page), ("backup-a", True, None)):
                with self.subTest(leaf=leaf, ok=ok), self.assertRaises(ValueError):
                    sessions.BackupPreviewSession(self.root, leaf, confirmed=ok, catalog_reader=reader,
                                                  chat_reader=projection)
        self.assertEqual(self.root.winfo_children(), children)
        self.assertEqual(self.draft.get(), "这是一份未提交的草稿")

    def test_close_before_idle_drains_without_starting_a_reader(self):
        s = self.session()
        self.assertFalse(s.closed_and_stopped())
        self.root.update()
        self.assertEqual(self.calls, [])
        s._flow.action.invoke()
        s.close()
        s.close()
        self.root.update()
        self.assertTrue(s.closed_and_stopped())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.root.winfo_children(), [self.draft])
        self.assertEqual(self.errors, [])

    def test_pending_initializer_is_not_a_stopped_worker_or_a_reader(self):
        entered, allow = Event(), Event()
        original = sessions._PreviewWorker.run

        def late_initializer(pool):
            entered.set()
            if not allow.wait(4):
                self.expired.set()
            original(pool)

        with patch.object(sessions._PreviewWorker, "run", late_initializer):
            s = self.session()
            self.addCleanup(allow.set)
            s._flow.action.invoke()
            self.wait(entered.is_set)
            s.close()
            self.assertFalse(self.expired.is_set())
            self.assertFalse(s.closed_and_stopped())
            self.assertEqual(self.calls, [])
            allow.set()
            self.wait(s.closed_and_stopped, pump=False)
            self.assertEqual(self.calls, [])
            self.assertEqual(self.errors, [])

    def test_rejected_start_queues_no_read_and_explicit_retry_reads_once(self):
        s = self.session()
        v = s._flow
        with patch.object(Thread, "start", side_effect=RuntimeError("no thread")):
            v.action.invoke()
            self.wait(lambda: "请重新确认" in v.note.cget("text"))
        self.assertEqual(self.calls, [])
        v.action.invoke()
        self.wait(lambda: v.tree.get_children() == (A, B))
        self.assertEqual([r[0] for r in self.calls], [("catalog", "backup-a")])
        s.close()
        self.wait(s.closed_and_stopped, pump=False)

    def test_abnormal_start_that_launched_a_worker_never_admits_or_replays_a_read(self):
        entered, release = Event(), Event()
        real_start, real_run = Thread.start, sessions._PreviewWorker.run
        def late(worker):
            entered.set()
            if not release.wait(4):
                self.expired.set()
            real_run(worker)
        def uncertain(worker):
            real_start(worker)
            raise RuntimeError("launch result lost")
        s = self.session()
        self.addCleanup(release.set)
        with patch.object(Thread, "start", uncertain), patch.object(sessions._PreviewWorker, "run", late):
            s._flow.action.invoke()
            self.wait(lambda: "请重新确认" in s._flow.note.cget("text"))
        self.assertTrue(entered.is_set())
        s.close()
        self.assertFalse(s.closed_and_stopped())
        release.set()
        self.wait(s.closed_and_stopped, pump=False)
        self.assertFalse(self.expired.is_set())
        self.assertEqual(self.calls, [])

    def test_interpreter_exit_drains_an_already_running_read_without_tk(self):
        # No GUI event loop or test-side join: the source-only process itself exits.
        script = """
import atexit, os
from threading import Event
from windows_ordinary_backup_preview_session import _ReadPool
entered, release, done = Event(), Event(), Event()
def check():
    if not done.is_set():
        os._exit(12)
atexit.register(check)
def admitted():
    entered.set()
    if release.wait(3):
        done.set()
pool = _ReadPool()
pool.submit(admitted)
assert entered.wait(2)
atexit.register(release.set)
"""
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_exact_choice_uses_one_thread_then_wm_close_retires_it(self):
        s = self.session()
        v = s._flow
        self.assertFalse(s.closed_and_stopped())
        v.action.invoke()
        self.wait(lambda: v.tree.get_children() == (A, B))
        self.assertIsNone(v.preview)
        v.tree.selection_set(B)
        v.action.invoke()
        self.wait(lambda: v.preview is not None)
        self.assertIn(f"只读消息 {B}", v.preview.text.get("1.0", "end-1c"))
        self.assertNotIn(f"只读消息 {A}", v.preview.text.get("1.0", "end-1c"))
        self.assertEqual([r[0] for r in self.calls], [("catalog", "backup-a"), ("chat", "backup-a", B)])
        worker = self.calls[0][1]
        self.assertIs(worker, self.calls[1][1])
        self.assertIsNot(worker, current_thread())
        self.assertTrue(all(row[2] is True for row in self.calls))
        v.window.tk.call(v.window.protocol("WM_DELETE_WINDOW"))
        self.wait(s.closed_and_stopped)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(v.preview)
        self.assertEqual(self.draft.get(), "这是一份未提交的草稿")
        self.assertEqual(self.errors, [])

    def test_close_during_reveal_detaches_now_reports_stopped_only_after_exit(self):
        s = self.session(hold_chat=True)
        v = s._flow
        v.action.invoke()
        self.wait(lambda: v.tree.get_children() == (A, B))
        v.tree.selection_set(B)
        v.action.invoke()
        self.wait(self.started.is_set)
        worker = self.calls[-1][1]
        s.close()
        self.assertFalse(self.expired.is_set())
        self.assertFalse(s.closed_and_stopped())
        self.assertTrue(worker.is_alive())
        self.assertTrue(v.closed)
        self.assertIsNone(v.preview)
        self.assertFalse(v.window.winfo_exists())
        ui_turn = []
        self.root.after_idle(lambda: ui_turn.append(True))
        self.wait(lambda: bool(ui_turn))
        self.release.set()
        self.wait(s.closed_and_stopped, pump=False)
        self.assertFalse(worker.is_alive())
        self.root.update()
        self.assertIsNone(v.preview)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.errors, [])

    def test_parent_destroy_detaches_read_no_tk_needed_for_external_observation(self):
        s = self.session(hold_catalog=True)
        s._flow.action.invoke()
        self.wait(self.started.is_set)
        rejected = []
        def try_close():
            try:
                s.close()
            except RuntimeError:
                rejected.append(True)
        probe = Thread(target=try_close)
        probe.start()
        probe.join(1)
        self.assertEqual(rejected, [True])
        self.destroy_root()
        self.assertIsNone(s._flow)
        self.assertFalse(self.expired.is_set())
        self.assertFalse(s.closed_and_stopped())
        self.release.set()
        self.wait(s.closed_and_stopped, pump=False)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.calls[0][1].is_alive())
        self.assertEqual(self.errors, [])

    def test_partial_widget_build_cleans_only_its_window_and_unused_pool(self):
        pool = sessions._ReadPool()
        with patch.object(sessions, "_ReadPool", return_value=pool), \
             patch.object(flow.ttk, "Frame", side_effect=RuntimeError("injected initial widget failure")):
            with self.assertRaises(RuntimeError):
                sessions.BackupPreviewSession(self.root, "backup-a", confirmed=True,
                                              catalog_reader=page, chat_reader=projection)
        self.assertTrue(pool.closed_and_stopped())
        self.assertEqual(self.root.winfo_children(), [self.draft])
        self.assertEqual(self.draft.get(), "这是一份未提交的草稿")
        self.assertEqual(self.errors, [])
