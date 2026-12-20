"""Ordinary readiness belongs to a live desktop, not a path or a title.

No server socket, lease, grants, model or credential handling. The backend
worker owns a real AssistantStore; only its local HTTP shell is replaced.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
import mobile_desktop_phone_setup as setup
import mobile_desktop_phone_setup_dialog as ui
import mobile_windows_private_acl as acl
import windows_launcher as launcher


class OrdinaryReadinessOwner(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="preview-owner-"))).resolve()
        if os.name == "nt":
            # Ordinary inherited directory, not the prepared private fixture.
            root = root / "Dottttt" / "data"
            root.mkdir(parents=True)
        self.path = root / "assistant.sqlite"
        self.title = "fixture title not in checklist"
        with closing(AssistantStore(self.path)) as store:
            self.selected = store.new_thread(self.title)["id"]
        before = self.path.read_bytes()
        self.addCleanup(lambda: self.assertEqual(list(root.iterdir()), [self.path]))
        self.addCleanup(lambda: self.assertTrue(self.path.read_bytes() == before))
        self.forbidden = []
        self.addCleanup(lambda: self.assertEqual(self.forbidden, []))
        for name in ("socket.socket", "socket.getaddrinfo", "socket.create_connection",
                     "ssl.SSLContext", "mobile_pairing_owner.OwnerMobilePairing.new_invitation",
                     "mobile_desktop_phone_setup.LoopbackMobileTextProvider",
                     "mobile_desktop_phone_setup_dialog.check_desktop_phone_setup",
                     "windows_launcher.run_trusted_mobile_desktop",
                     "windows_launcher.run_trusted_outbound_desktop"):
            self.enterContext(patch(name, new=self._deny))
        self.checked = self.enterContext(patch.object(setup, "_check_workspace",
                                                      wraps=setup._check_workspace))
        # Exercise real selection/target methods without constructing Tk widgets.
        self.window = object.__new__(launcher.InstalledWindow)
        self.window.chat_id = self.selected
        self.window.thread_rows = [{"id": self.selected}]
        self.window.chat_title = SimpleNamespace(get=lambda: self.title)
        self.window._phone_setup_generation = 1
        self.window._phone_setup_context = None

    def _deny(self, *_args, **_kw):
        self.forbidden.append("unexpected effect")
        raise AssertionError("unexpected setup effect")

    def _current(self):
        return self.window._current_phone_setup_target()

    @contextmanager
    def _ordinary(self):
        stopped = Event()
        backend = launcher.Backend(self.path, 8765)
        self.window._phone_setup_context = backend.phone_setup_context
        self.assertIsNone(self._current())
        connect = sqlite3.connect
        opened = []

        def single(db, *args, **kwargs):
            if current_thread() is not backend._thread or db != self.path or opened:
                self._deny()
            opened.append(True)
            return connect(db, *args, **kwargs)

        def local_only(db, port, model, _url, *, on_ready):
            self.assertIsNone(model)
            with closing(AssistantStore(db)) as store:
                on_ready(SimpleNamespace(server_port=port, assistant=SimpleNamespace(store=store),
                                         shutdown=stopped.set))
                if not stopped.wait(15):
                    self._deny()

        with patch.object(launcher, "serve", new=local_only), patch.object(sqlite3, "connect", new=single):
            backend._thread.start()
            try:
                self.assertEqual(backend._ready.get(timeout=8), 8765)
                self.assertIsNotNone(self._current())
                yield
            finally:
                stopped.set()
                backend._thread.join(8)
            self.assertFalse(backend._thread.is_alive())
            self.assertIsNone(backend._error)
            self.assertIsNone(self._current())
            self.assertEqual(opened, [True])

    def _preview(self):
        return ui.DesktopPhoneSetupPreview(self._current(), self._current, self._deny)

    def _finish_read(self, preview):
        workers = []
        factory = ui.Thread

        def track(**kwargs):
            worker = factory(**kwargs)
            workers.append(worker)
            return worker

        with patch.object(ui, "Thread", new=track):
            self.assertTrue(preview.begin_readiness())
            self.assertFalse(preview.begin_readiness())
            worker, = workers
            worker.join(8)
            self.assertFalse(worker.is_alive())
            self.assertTrue(preview.busy)
            self.assertFalse(preview._pending[0].empty())  # real result queued, not yet taken by Tk

    def test_default_and_unconfirmed_target_do_not_probe_the_workspace(self):
        with self._ordinary():
            preview = self._preview()
            self.assertTrue(preview.can_check_readiness)
            self.assertFalse(preview.can_choose)
            self.assertFalse(preview.busy)
            self.assertIsNone(preview.copyable_checklist())
            ctx = self._current().context
            self.assertEqual(setup.check_desktop_phone_readiness(context=ctx,
                             confirmed_thread_id=self.selected).workspace_state, "unchecked")
            self.assertEqual(setup.check_desktop_phone_readiness(enabled=True,
                             context=ctx, confirmed_thread_id=None).workspace_state, "not_confirmed")
            self.checked.assert_not_called()
            preview.close()

    def test_same_path_title_id_and_generation_do_not_adopt_previous_backend_result(self):
        with self._ordinary():
            old = self._current()
            preview = self._preview()
            self._finish_read(preview)
            self.checked.assert_called_once()
        with self._ordinary():
            new = self._current()
            self.assertIsNot(old.context.assistant, new.context.assistant)
            self.assertEqual((old.selection_generation, old.title, old.context.workspace_db,
                              old.context.selected_thread_id), (new.selection_generation, new.title,
                              new.context.workspace_db, new.context.selected_thread_id))
            preview.poll()
            self.assertTrue(preview.stale)
            self.assertFalse(preview.can_check_readiness)
            self.assertIsNone(preview.copyable_checklist())
            self.assertFalse(preview.begin_readiness())
            self.checked.assert_called_once()

    def test_path_failure_stops_before_any_sql_and_does_not_send_user_back_to_selection(self):
        with self._ordinary(), patch.object(setup._LocalPaths, "check",
                                            side_effect=OSError(str(self.path))) as path_check, \
                patch.object(setup, "_current_thread_exists", new=self._deny):
            preview = self._preview()
            self._finish_read(preview)
            preview.poll()
            note = preview.copyable_checklist()
            self.assertEqual(note, preview.notice[1])
            self.assertIn("未检查会话", note)
            self.assertIn("未能确认数据目录，未检查主数据库。", note)
            self.assertIn("无需更换会话", note)
            for private in (self.title, self.selected, str(self.path.parent), "重新选择"):
                self.assertNotIn(private, note)
            self.assertTrue(preview.can_check_readiness)
            self.assertFalse(preview.can_choose)
            path_check.assert_called_once_with(self.path.parent, directory=True, private=True)
            self.checked.assert_called_once()
        self.assertIsNone(preview.copyable_checklist())

    def test_db_gate_failure_does_not_read_threads_or_expose_path_or_cause(self):
        calls = []
        def check(path, *, directory=False, private=False):
            calls.append((path, directory, private))
            if directory:
                return self.path.parent, self.path.parent.lstat()
            raise PermissionError(str(self.path) + " synthetic operator secret")

        with self._ordinary(), patch.object(setup._LocalPaths, "check", side_effect=check), \
             patch.object(setup, "_current_thread_exists", new=self._deny):
            preview = self._preview()
            self._finish_read(preview)
            preview.poll()
            note = preview.copyable_checklist()
            self.assertEqual(note, preview.notice[1])
            self.assertIn("数据目录已核对，未能确认主数据库。", note)
            self.assertIn("未检查会话", note)
            for unsafe in (str(self.path), self.selected, self.title, "synthetic operator secret",
                           "未检查主数据库", "权限错误"):
                self.assertNotIn(unsafe, note)
            self.assertEqual(calls, [(self.path.parent, True, True),
                                     (str(self.path), False, os.name == "nt")])
            self.checked.assert_called_once()
        self.assertIsNone(preview.copyable_checklist())

    def test_unprepared_windows_scope_is_not_fixed_and_retired_checklist_is_not_copyable(self):
        decisions = []
        policy = acl._private_sddl

        def observe(*args, **kwargs):
            verdict = policy(*args, **kwargs)
            decisions.append(verdict)  # no account or descriptor in evidence
            return verdict

        with self._ordinary(), patch.object(acl, "_private_sddl", new=observe):
            preview = self._preview()
            self._finish_read(preview)
            preview.poll()
            note = preview.copyable_checklist()
            self.assertIsNotNone(note)
            self.assertIn("配对：未启动", note)
            self.assertIn("本机模型：未配置", note)
            if os.name == "nt":
                # Confirm the ordinary inherited-path refusal without changing
                # any owner or ACL. An unexpectedly prepared runner must not pass.
                self.assertIn(False, decisions)
                self.assertIn("本机工作区：未能确认是否私有，未检查会话。", note)
                self.assertNotIn("重新选择", note)
            else:
                # Disposable POSIX private directory is deliberately not NTFS.
                self.assertEqual(decisions, [])
                self.assertIn("本机工作区：已核对", note)
            for private in (self.title, self.selected, str(self.path.parent)):
                self.assertNotIn(private, note)
            self.checked.assert_called_once()
        self.assertIsNone(preview.copyable_checklist())
        self.assertTrue(preview.stale)
        self.assertFalse(preview.begin_readiness())
        self.checked.assert_called_once()


if __name__ == "__main__":
    unittest.main()
