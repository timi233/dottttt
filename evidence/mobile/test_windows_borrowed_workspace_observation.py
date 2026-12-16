"""Fixture-only observation of one already-owned app row. No product entry.

The Windows case needs prepared scratch NTFS custody before opening the
stores. POSIX only exercises the borrow/lifetime rules; it cannot attest
Win32 file identity. No bootstrap fixture, pairing or transport is used.
"""
from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore, existing_thread_stamp
from mobile_windows_app_preflight import _AppNative, _SIDECARS, _local_shape, _reviewed_path
import server
from server import Workbench
import test_mobile_windows_owned_sqlite_scope as scope


_ROW = "SELECT rowid, created_at FROM main.assistant_threads WHERE id=? COLLATE BINARY LIMIT 2"
_ID = re.compile(r"[a-f0-9]{32}\Z")


def _check_sidecars(root, native=None):
    for name in (scope._APP, scope._LOCK):
        for suffix in _SIDECARS:
            path = root / (name + suffix)
            try:
                if native is None:
                    path.lstat()
                else:
                    native.close(native.open(str(path)))
            except FileNotFoundError as error:
                if native is None or getattr(error, "winerror", None) == 2:
                    continue
                raise
            # A fixed fixture basename, never a workspace path or file data.
            raise scope._Changed(f"unexpected fixture sidecar: {name}{suffix}")


@contextmanager
def _held_paths(root):
    if os.name != "nt":
        with scope._anchors(root) as (_, paths):  # Not NTFS evidence.
            def current():
                paths()
                _check_sidecars(root)

            current()
            yield current
            current()
        return
    native = _AppNative()
    drive, parts = _local_shape(str(root))
    if not parts or not native.fixed_ntfs(drive):
        raise scope._Changed("local fixed NTFS required")
    with ExitStack() as held:
        name, entries = drive, []
        for i, part in enumerate(parts):
            handle = native.open_directory(name, read_acl=False)
            held.callback(native.close, handle)
            _reviewed_path(native, handle, name, directory=True)
            entries.append((name, handle, native.identity(handle)))
            name += ("" if i == 0 else "\\") + part
        if name != str(root):
            raise scope._Changed("unexpected ancestry")

        _, paths = held.enter_context(scope._anchors(root))

        def current():
            for name, handle, expected in entries:
                _reviewed_path(native, handle, name, directory=True)
                if native.identity(handle) != expected:
                    raise scope._Changed("ancestor identity changed")
            paths()
            _check_sidecars(root, native)

        current()
        yield current
        current()


def _main(db, expected):
    if type(db) is not sqlite3.Connection:
        return False
    with closing(db.execute("PRAGMA database_list")) as cursor:
        # No normcase: an NTFS directory can be case sensitive.
        return ([tuple(row) for row in cursor] == [(0, "main", str(expected))]
                and db.execute("PRAGMA journal_mode").fetchone()[0] == "delete")


class _Observation:
    """Fixture-owned point observation, not a grant, proof object or setting."""

    def __init__(self, stack, root):
        # Bind the fixtures here, never retroactively bless caller-supplied
        # connections using a path or PRAGMA. No UI or service starts here.
        self._identity_current = stack.enter_context(_held_paths(root))
        path = self._path = root / "assistant.sqlite"
        work = self._work = stack.enter_context(closing(Workbench(path, model=None)))
        stack.enter_context(work.lock)  # Quiesce the live, empty worker.
        store = self._store = stack.enter_context(closing(AssistantStore(path)))
        self._connection, self._work_conn = store._db, work.db
        self._core, self._inbox_conn = work.core, work.core._db
        self._lease_conn, self._worker = work.owner, work.worker
        if (not all(_main(db, path) for db in (store._db, work.db, work.core._db))
                or not _main(work.owner, root / "assistant.sqlite.service-lock")
                or not work.owner.in_transaction):
            raise scope._Changed("unbound fixture")
        self._identity_current()
        store._db.execute("PRAGMA busy_timeout=0")  # Fixture setup only.
        work.db.execute("PRAGMA busy_timeout=0")  # Contention witness only.
        self._thread = current_thread()
        self._revision, self._row, self._stamp, self._closed = 0, None, None, False
        self._retired = False
        # Only for an isolated fixture that owns these otherwise unused
        # callbacks. in_transaction alone could be a new deferred BEGIN.
        for db in (work.owner, work.db, work.core._db):
            db.set_trace_callback(self._retire)
            stack.callback(db.set_trace_callback, None)
        stack.callback(self.close)

    def _retire(self, _sql):
        self._retired = True

    def select(self, row, stamp):
        if current_thread() is not self._thread or self._closed:
            raise scope._Changed("retired fixture")
        if type(row) is not str or _ID.fullmatch(row) is None or type(stamp) is not bytes or len(stamp) != 32:
            raise scope._Changed("invalid fixture selection")
        self._revision += 1
        self._row, self._stamp = row, stamp

    def close(self):
        if current_thread() is not self._thread:
            raise scope._Changed("wrong fixture thread")
        self._closed, self._row, self._stamp = True, None, None
        self._revision += 1

    def _current(self, revision, row):
        work = self._work
        return (not self._closed and not self._retired and current_thread() is self._thread
                and self._revision == revision and self._row == row
                and self._store._db is self._connection and not self._connection.in_transaction
                and work.model is None and type(work.db_path) is type(self._path)
                and str(work.db_path) == str(self._path)
                and work.db is self._work_conn and not self._work_conn.in_transaction
                and work.core is self._core and self._core._db is self._inbox_conn
                and not self._inbox_conn.in_transaction
                and work.owner is self._lease_conn and self._lease_conn.in_transaction
                and work.worker is self._worker and self._worker.is_alive() and not work.stop.is_set())

    def observe(self, *, confirmed=False, store=None, work=None, selected=None, _test_barrier=None):
        if (confirmed is not True or current_thread() is not self._thread or self._closed
                or store is not self._store or work is not self._work
                or type(selected) is not str or selected != self._row):
            return False
        revision, expected = self._revision, self._stamp
        # Never wait on an application lock or create a second SQLite take.
        if not work.lock.acquire(blocking=False):
            return False
        try:
            if not store._lock.acquire(blocking=False):
                return False
            try:
                if not self._current(revision, selected):
                    return False
                self._identity_current()
                # Keep the rollback-mode read cursor positioned on the row
                # during the barrier and identity check. Fetching the only
                # result first can step the statement to DONE, losing its lock.
                with closing(self._connection.execute(_ROW, (selected,))) as cursor:
                    if _test_barrier is not None:
                        _test_barrier()
                    self._identity_current()
                    if not self._current(revision, selected):
                        return False
                    rows = cursor.fetchall()
                return (len(rows) == 1 and existing_thread_stamp(selected, *rows[0]) == expected
                        and self._current(revision, selected))
            finally:
                store._lock.release()
        except (OSError, TypeError, ValueError, sqlite3.Error):
            return False
        finally:
            work.lock.release()


@unittest.skipUnless(os.name in ("nt", "posix"), "requires Windows NTFS or POSIX fixture")
class BorrowedWorkspaceObservation(unittest.TestCase):
    _privatize = scope.OwnedSQLiteScopeTests.privatize

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="same-owner-observation-"))).resolve()
        self.root = self.home / "selected"
        self.root.mkdir(mode=0o700)
        self._privatize(self.root, directory=True)
        self.path = self.root / "assistant.sqlite"
        self.lock_path = self.root / "assistant.sqlite.service-lock"
        self.effects = []
        self.enterContext(patch.object(socket, "socket", side_effect=self._deny))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=self._deny))
        self.enterContext(patch.object(server, "ask_model", side_effect=self._deny))
        with closing(AssistantStore(self.path)) as store:
            self.a, self.b = (store.new_thread("same fixture title")["id"] for _ in range(2))
            self.stamps = {key: existing_thread_stamp(key, *store._db.execute(_ROW, (key,)).fetchone())
                           for key in (self.a, self.b)}
        # Seed one committed SQLite page in the new synthetic lease before
        # capture. BEGIN IMMEDIATE on a zero-page SQLite file can otherwise
        # create a rollback journal just to initialize page one. Workbench
        # still opens its own connection and obtains the actual owner lock.
        self.assertFalse(self.lock_path.exists())
        with closing(sqlite3.connect(self.lock_path, isolation_level=None)) as lease:
            lease.execute("PRAGMA user_version=1")
            self.assertEqual(lease.execute("PRAGMA page_count").fetchone(), (1,))
        with closing(Workbench(self.path, model=None)):
            pass
        self._privatize(self.path)
        self._privatize(self.lock_path)
        # Only take raw file snapshots with every SQLite handle closed. On POSIX
        # closing an unrelated raw fd of a live DB can remove SQLite's locks.
        before = self._files()
        self.addCleanup(lambda: self.assertTrue(self._files() == before, "fixture files changed"))
        self.observer = _Observation(self.enterContext(ExitStack()), self.root)
        self.store, self.work = self.observer._store, self.observer._work
        self.observer.select(self.a, self.stamps[self.a])
        self.sql = 0
        self.allowed = self._changes()
        self.addCleanup(self._relax_fixture_audit)
        self.store._db.set_authorizer(self._authorizer)
        self.store._db.set_trace_callback(self._trace)
        self.enterContext(patch.object(sqlite3, "connect", side_effect=self._deny))

    def _deny(self, *_args, **_kwargs):
        self.effects.append(True)
        raise AssertionError("fixture attempted an additional effect")

    def _files(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()}

    def _changes(self):
        return tuple(db.total_changes for db in
                     (self.store._db, self.work.db, self.work.core._db, self.work.owner))

    def _relax_fixture_audit(self):
        self.store._db.set_authorizer(None)
        self.store._db.set_trace_callback(None)
        self.assertEqual(self._changes(), self.allowed)
        self.assertEqual(self.effects, [])
        self.assertTrue(self.work.owner.in_transaction)

    def _trace(self, _stmt):
        self.sql += 1  # Never retain the expanded query or selection.

    def _authorizer(self, action, table, column, dbname, source):
        if (action == sqlite3.SQLITE_SELECT and source is None
                or action == sqlite3.SQLITE_READ and table == "assistant_threads"
                and type(column) is str and column.lower() in {"rowid", "created_at", "id"}
                and dbname == "main" and source is None):
            return sqlite3.SQLITE_OK
        self.effects.append(True)
        return sqlite3.SQLITE_DENY

    def _read(self, **kw):
        return self.observer.observe(**(dict(confirmed=True, store=self.store, work=self.work, selected=self.a) | kw))

    def test_only_the_exact_current_owner_and_selection_read_one_row(self):
        self.assertFalse(self.observer.observe())
        with self.assertRaises(scope._Changed):
            self.observer.select(self.a, bytearray(self.stamps[self.a]))
        for wrong in (dict(confirmed=1), dict(store=object()), dict(work=object()), dict(selected=self.b)):
            self.assertFalse(self._read(**wrong))
        self.assertEqual(self.sql, 0)
        self.assertTrue(self._read())
        self.assertEqual(self.sql, 1)

    def test_same_title_or_missing_row_never_salvages_the_selection(self):
        self.observer.select(self.a, self.stamps[self.b])
        self.assertFalse(self._read())
        missing = "f" * 32
        self.assertNotIn(missing, (self.a, self.b))
        self.observer.select(missing, self.stamps[self.a])
        self.assertFalse(self._read(selected=missing))
        self.assertEqual(self.sql, 2)

    def test_aba_selection_and_close_discard_in_flight_read(self):
        def aba():
            self.observer.select(self.b, self.stamps[self.b])
            self.observer.select(self.a, self.stamps[self.a])
        self.assertFalse(self._read(_test_barrier=aba))
        self.assertEqual(self.sql, 1)
        self.assertFalse(self._read(_test_barrier=self.observer.close))
        self.assertFalse(self._read())
        self.assertEqual(self.sql, 2)

    def test_identity_recheck_failure_discards_late_result(self):
        calls = []
        original = self.observer._identity_current

        def changed():
            if calls:
                raise scope._Changed("scoped fixture recheck failed")
            original()
            calls.append(True)
        with patch.object(self.observer, "_identity_current", changed):
            self.assertFalse(self._read())
        self.assertEqual(calls, [True])
        self.assertEqual(self.sql, 1)

    def test_retired_lease_cannot_return_as_an_unreserved_transaction(self):
        def replace():
            self.work.owner.rollback()
            self.work.owner.execute("BEGIN")
            self.assertTrue(self.work.owner.in_transaction)

        self.assertFalse(self._read(_test_barrier=replace))
        self.assertFalse(self._read())
        self.assertEqual(self.sql, 1)

    def test_rollback_read_is_pinned_during_the_recheck(self):
        # The contender is Workbench's pre-existing connection. Neither
        # the observation nor this fault injection opens another database.
        def contend():
            with self.assertRaises(sqlite3.OperationalError) as error:
                self.work.db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

        # Even attempted Workbench SQL retires this quiescent witness.
        self.assertFalse(self._read(_test_barrier=contend))
        self.assertEqual(self.sql, 1)
        # Positive control: same contender can reserve after cursor close.
        self.work.db.execute("BEGIN EXCLUSIVE")
        self.assertTrue(self.work.db.in_transaction)
        self.work.db.rollback()

    def test_cannot_substitute_live_peer_or_bound_configuration(self):
        for name, value in (("model", "not-offline"), ("db", self.work.core._db),
                            ("db_path", str(self.path)), ("db_path", self.root / "Assistant.sqlite")):
            with self.subTest(name=name), patch.object(self.work, name, value):
                self.assertFalse(self._read())
        with patch.object(self.work.core, "_db", self.work.db):
            self.assertFalse(self._read())
        self.assertEqual(self.sql, 0)

    def test_busy_store_or_wrong_thread_never_enters_sql(self):
        held, release, done = Event(), Event(), []

        def other_thread():
            done.append(self._read())
            with self.store._lock:
                held.set()
                release.wait(5)

        worker = Thread(target=other_thread, daemon=True)
        worker.start()
        try:
            self.assertTrue(held.wait(5))
            self.assertFalse(self._read())
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(done, [False])
        self.assertEqual(self.sql, 0)


if __name__ == "__main__":
    unittest.main()
