"""Private first-use storage custody, with no production listener or model."""
from contextlib import closing
import ctypes as C
import os
from pathlib import Path
from queue import Queue
import socket
import sqlite3
import ssl
from threading import Thread, current_thread
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore
from mobile_windows_private_acl import _INVALID_HANDLE
import mobile_windows_private_workspace as creation
import server
import test_windows_private_workspace_creation as provision


class FirstOpenScopeContract(unittest.TestCase):
    def test_literal_confirmation_no_path_and_no_platform_fallback(self):
        with patch.object(creation, "_local_vendor", side_effect=AssertionError("unexpected profile")):
            for confirmation in (None, False, 1, "created_local_only"):
                with self.assertRaises(ValueError):
                    with creation._new_private_workspace_owner(confirmed=confirmation):
                        self.fail("unconfirmed")
            with self.assertRaises(TypeError):
                creation._new_private_workspace_owner(confirmed=True, path="never")
            if os.name != "nt":
                with self.assertRaises(ValueError):
                    with creation._new_private_workspace_owner(confirmed=True):
                        self.fail("unsupported")

    def test_same_thread_one_use_and_stale_review_denied(self):
        calls = []
        claim = creation._PrivateWorkspaceFirstOpen(Path("never_opened"),
            lambda: calls.append("preopen"), lambda: calls.append("owned"))
        rejected = Queue()

        def foreign():
            try:
                with claim.open():
                    rejected.put(False)
            except ValueError:
                rejected.put(True)

        thread = Thread(target=foreign, daemon=True)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual((rejected.get_nowait(), calls), (True, []))
        with claim.open() as (_, review):
            review()
            with self.assertRaises(ValueError):
                with claim.open():
                    self.fail("reused")
        self.assertEqual(calls, ["preopen", "owned", "owned"])
        with self.assertRaises(ValueError):
            review()

    def test_timed_out_during_preopen_and_preopen_failure_both_terminal(self):
        def unexpected():
            self.fail("unexpected post-open review")

        with patch.object(creation, "monotonic_ns", side_effect=[0, 0, 1_000_000_000]):
            expired = creation._PrivateWorkspaceFirstOpen(Path("never"), lambda: None, unexpected)
            with self.assertRaisesRegex(ValueError, "expired"):
                with expired.open():
                    self.fail("expired witness used")
        with self.assertRaises(ValueError):
            with expired.open():
                self.fail("expired witness reused")

        def fail():
            raise OSError("synthetic no stable identity")

        bad = creation._PrivateWorkspaceFirstOpen(Path("never"), fail, unexpected)
        with self.assertRaises(OSError):
            with bad.open():
                self.fail("invalid witness used")
        with self.assertRaises(ValueError):
            with bad.open():
                self.fail("invalid witness reused")


@unittest.skipUnless(os.name == "nt", "actual fixed NTFS required")
class NativeSameCallStorage(unittest.TestCase):
    def setUp(self):
        provision.NativeWindowsFreshCreation.setUp(self)
        self.app, self.lease = self.slot / creation._APP, self.slot / creation._LEASE
        for target, name in ((socket, "getaddrinfo"), (socket, "create_connection"), (ssl, "SSLContext"),
                             (server, "serve"), (server, "ThreadingHTTPServer"), (server, "ask_model")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("unexpected outside effect")))

    def _on_owner(self, run):
        result = Queue()
        caller = current_thread()

        def execute():
            try:
                self.assertIsNot(current_thread(), caller)
                run()
            except BaseException as error:
                result.put(error)
            else:
                result.put(None)

        worker = Thread(target=execute, daemon=True, name="isolated-same-call-storage")
        worker.start()
        worker.join(12)
        self.assertFalse(worker.is_alive())
        error = result.get_nowait()
        if error is not None:
            raise error

    def _no_delete(self, required):
        for file in (self.slot, self.app, self.lease):
            # Passive request for DELETE access, not a rename or deletion.
            handle = self.api._open(str(file), 0x10000, 7, None, 3, 0x02200000, None)
            if handle in (None, _INVALID_HANDLE):
                code = C.get_last_error()
                self.assertTrue(required, code)
                self.assertEqual(code, 32)  # ERROR_SHARING_VIOLATION
            else:
                self.assertTrue(self.api.close(handle))
                self.assertFalse(required, "original no-delete hold was not present")

    def _lease_busy(self):
        with closing(sqlite3.connect(self.lease.as_uri() + "?mode=rw", uri=True, timeout=0,
                                     isolation_level=None)) as rival:
            try:
                rival.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    return True
                raise
            rival.rollback()
            return False

    def _five_connections(self, work, store, actions):
        named = (("lease", work.owner), ("inbox", work.core._db), ("workbench", work.db),
                 ("assistant", store._db), ("markdown", actions.db))
        self.assertTrue(all(type(db) is sqlite3.Connection for _, db in named))
        self.assertEqual(len({id(db) for _, db in named}), 5)
        return named

    def _all_stores_closed_under_guard(self, named, verify):
        # Keep strong references so neither GC nor process exit can account for
        # release; in_transaction has no SQLite statement, read or busy wait.
        for name, db in named:
            with self.subTest(storage=name):
                with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                    _ = db.in_transaction
        verify()
        self._no_delete(True)
        self.assertFalse(self._lease_busy())

    def _never_reopen(self):
        before = {p.name: p.read_bytes() for p in self.slot.iterdir()}
        with self.assertRaises(ValueError):
            with creation._new_private_workspace_owner(confirmed=True):
                self.fail("adopted an existing slot")
        self.assertEqual({p.name: p.read_bytes() for p in self.slot.iterdir()}, before)

    def test_real_first_write_live_journal_and_last_store_release_without_listener(self):
        def use_created():
            with creation._new_private_workspace_owner(confirmed=True) as claim:
                self._no_delete(True)
                with claim.open() as (app, verify):
                    self.assertEqual(app, self.app)
                    with closing(server.Workbench(app)) as wb:
                        self.assertTrue(wb.owner.in_transaction)
                        with closing(AssistantStore(app)) as store:
                            with closing(server.MarkdownActions(app)) as actions:
                                named = self._five_connections(wb, store, actions)
                                api = AssistantAPI(store, None, 11434, actions=actions)
                                row = api.handle("POST", ROOT + "/threads", {"title": "first independent note"})
                                self.assertEqual(row["title"], "first independent note")
                                with store._tx(write=True):
                                    store._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                                      ("synthetic in-flight write", row["id"]))
                                    self.assertTrue(self.app.with_name(self.app.name + "-journal").exists())
                                    verify()  # Identity only; a legitimate journal must not revoke it.
                                self.assertTrue(self._lease_busy())
                                self._no_delete(True)
                            self.assertTrue(self._lease_busy())
                            self._no_delete(True)
                        self.assertTrue(self._lease_busy())
                        self._no_delete(True)
                    self._all_stores_closed_under_guard(named, verify)
                with self.assertRaises(ValueError):
                    verify()
            self._no_delete(False)
            self._never_reopen()

        self._on_owner(use_created)

    def test_construct_failure_with_lease_still_releases_before_final_guard_exit(self):
        def use_created():
            with creation._new_private_workspace_owner(confirmed=True) as claim:
                with claim.open() as (app, _):
                    def fail(*_):
                        self.assertTrue(self._lease_busy())
                        self._no_delete(True)
                        raise sqlite3.OperationalError("synthetic inbox unavailable")

                    with patch.object(server, "Inbox", fail), self.assertRaises(sqlite3.OperationalError):
                        server.Workbench(app)
                    self.assertFalse(self._lease_busy())
                    self._no_delete(True)
            self._no_delete(False)
            self._never_reopen()

        self._on_owner(use_created)

    def test_artificial_post_close_unwind_retires_all_stores_under_native_guards(self):
        def use_created():
            order = []

            with creation._new_private_workspace_owner(confirmed=True) as claim:
                with claim.open() as (app, verify):
                    with self.assertRaisesRegex(RuntimeError, "synthetic post-close unwind"):
                        with closing(server.Workbench(app)) as work:
                            with closing(AssistantStore(app)) as store:
                                try:
                                    with closing(server.MarkdownActions(app)) as actions:
                                        named = self._five_connections(work, store, actions)
                                        self._no_delete(True)
                                        self.assertTrue(work.owner.in_transaction)
                                    order.append("actions already closed")
                                    # Force cleanup to unwind only after the
                                    # real MarkdownActions.close() succeeded.
                                    raise RuntimeError("synthetic post-close unwind")
                                finally:
                                    self.assertTrue(self._lease_busy())
                                    self._no_delete(True)
                    self.assertEqual(order, ["actions already closed"])
                    self._all_stores_closed_under_guard(named, verify)
            self._no_delete(False)
            self._never_reopen()

        self._on_owner(use_created)

    def test_create_only_success_never_becomes_live_storage_ownership(self):
        self.assertEqual(creation.create_windows_private_workspace(confirmed=True), "created_local_only")
        self._no_delete(False)
        self._on_owner(self._never_reopen)
