"""Service lease lifetime checks on the offline, disposable Backend only.

No user path, listener, model or read on any live application connection.
The rival only attempts the existing service lock with a zero busy timeout.
"""
from contextlib import closing, contextmanager
import os
import sqlite3
from threading import current_thread
import unittest
from unittest.mock import patch

from evidence.desktop import test_windows_offline_backend_prebinding as base
import server


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or portable fixture")
class OfflineLeaseLifetime(base._OfflineBackendFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._seed("prepared")
        self.connect = sqlite3.connect

    def _held(self):
        # Contention witness only; not an identity proof or authorization.
        with closing(self.connect(self.lease.as_uri() + "?mode=rw", uri=True,
                                  isolation_level=None, timeout=0)) as rival:
            try:
                rival.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    return True
                raise
            rival.rollback()
            return False

    def test_lease_protects_every_store_until_its_last_close(self):
        owner = []
        states = []

        def ready(httpd, paths, opened):
            owner.append(current_thread())
            paths()
            states.append(("ready", self._held()))

        def observed(label, close):
            def checked(store):
                self.assertIs(current_thread(), owner[0])
                states.append((label, self._held()))
                close(store)
            return checked

        with patch.object(server.MarkdownActions, "close", observed("actions", server.MarkdownActions.close)), \
                patch.object(server.AssistantStore, "close", observed("assistant", server.AssistantStore.close)):
            result, timeline = self._run_backend(probe=True, after_ready=ready)

        self.assertEqual(result, 8765)
        self.assertEqual(timeline[-1], "stores closed under guards")
        self.assertFalse(self._held())
        self.assertEqual(states, [("ready", True), ("actions", True), ("assistant", True)])

    def test_partial_workbench_init_retires_lease_before_native_guards_leave(self):
        states = []
        original = base._held_paths

        @contextmanager
        def guards(root):
            with original(root) as current:
                try:
                    yield current
                finally:
                    current()
                    states.append(("leaving guards", self._held()))

        def unavailable(*_):
            states.append(("before inbox", self._held()))
            raise sqlite3.OperationalError("synthetic unavailable inbox")

        with patch.object(base, "_held_paths", guards), patch.object(server, "Inbox", unavailable):
            result, timeline = self._run_backend(probe=True, after_ready=self._deny)
        self.assertIsNone(result)
        self.assertEqual(timeline[-2:], ["lease", "closed HTTP double"])
        self.assertEqual(states, [("before inbox", True), ("leaving guards", False)])

    def test_schema_errors_release_all_previously_opened_connections(self):
        # Keep even failed constructors' connections strongly referenced.
        # No destructor or later GC pass can make these assertions pass.
        for fail_at, label in enumerate(("lease", "inbox", "workbench", "assistant", "actions"), 1):
            with self.subTest(storage=label):
                opened, leaked, retired = [], [], []
                original = base._held_paths

                def observed(*args, **kwargs):
                    db = self.connect(*args, **kwargs)
                    opened.append(db)
                    if len(opened) == fail_at:
                        db.set_authorizer(lambda *_: sqlite3.SQLITE_DENY)
                    return db

                @contextmanager
                def guards(root):
                    with original(root) as current:
                        try:
                            yield current
                        finally:
                            current()
                            for index, db in enumerate(opened, 1):
                                try:
                                    _ = db.in_transaction
                                except sqlite3.ProgrammingError:
                                    continue
                                leaked.append(index)
                                db.close()  # Only clean up an already-failed fixture.
                            retired.append(not self._held())

                with patch.object(base, "_held_paths", guards), patch.object(sqlite3, "connect", observed):
                    result, timeline = self._run_backend(probe=True, after_ready=self._deny)
                self.assertIsNone(result)
                self.assertEqual(len(opened), fail_at)
                self.assertEqual(timeline[-1], "closed HTTP double")
                self.assertEqual(leaked, [])
                self.assertEqual(retired, [True])

    def test_action_close_error_still_closes_assistant_with_lease_held(self):
        close_actions, close_store = server.MarkdownActions.close, server.AssistantStore.close
        states = []

        def uncertain(actions):
            close_actions(actions)
            states.append(("actions", self._held()))
            raise sqlite3.OperationalError("synthetic close error after actual close")

        def tracked(store):
            close_store(store)
            states.append(("assistant", self._held()))

        with patch.object(server.MarkdownActions, "close", uncertain), \
                patch.object(server.AssistantStore, "close", tracked):
            result, timeline = self._run_backend(probe=True, after_ready=lambda *_: None)
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[-1], "closed HTTP double")
        self.assertFalse(self._held())
        self.assertEqual(states, [("actions", True), ("assistant", True)])
