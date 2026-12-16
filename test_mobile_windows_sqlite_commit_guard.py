"""Evidence-only commit fence using synthetic local verified-lease objects.

No access to live role exchange, installed authority, server, model or device.
The stand-in tests a co-located cutoff ordering; it is not production custody.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from threading import Lock
import os
import sqlite3
import unittest
from unittest.mock import patch

from assistant_store import existing_thread_stamp
import test_mobile_windows_owned_sqlite_scope as storage


_WITHHELD_AFTER_COMMIT = object()  # No snapshot; local commit counter is honest.


class _Refused(ValueError):
    pass


@dataclass(frozen=True)
class _Selection:
    workspace: storage._Expected
    thread: str
    row: tuple


@dataclass(frozen=True)
class _VerifiedChildPlaceholder:
    child: object
    selection: _Selection


class _FixtureVerifier:
    def __init__(self):
        self._lock = Lock()
        self._live = None

    def rotate_to(self, child, selection):
        # Test driver stands in for an independent verifier. This does not
        # convert transport labels, a PID, SQL or a request into a permit.
        with self._lock:
            self._live = _VerifiedChildPlaceholder(child, selection)
            return self._live

    def revoke(self):
        with self._lock:
            self._live = None

    def _exact(self, lease, selection):
        return (type(lease) is _VerifiedChildPlaceholder and self._live is lease
                and lease.selection == selection)

    def matches(self, lease, selection):
        with self._lock:
            return self._exact(lease, selection)

    @contextmanager
    def at_commit(self, lease, selection):
        # Only this local test source shares the cutoff lock. It does not
        # serialize against process death or an external verifier/OS.
        with self._lock:
            if not self._exact(lease, selection):
                raise _Refused("verified child lease no longer exact")
            yield


def _read(db, thread):
    row = db.execute("SELECT rowid,created_at,title FROM app.assistant_threads "
                     "WHERE id=? COLLATE BINARY", (thread,)).fetchone()
    if row is None:
        raise _Refused("selected workspace row absent")
    return existing_thread_stamp(thread, *row[:2]), row[2]


def _observe_and_commit(*, enabled=False, verifier=None, lease=None,
                        selection=None, metadata=None, after_read=None):
    if (enabled is not True or type(verifier) is not _FixtureVerifier
            or type(selection) is not _Selection or not verifier.matches(lease, selection)):
        return None
    committed = False
    try:
        with storage._anchors(selection.workspace.root, selection.workspace) as (_, current):
            path = selection.workspace.root / storage._APP
            with closing(sqlite3.connect(metadata.as_uri() + "?mode=rw", uri=True,
                                         isolation_level=None, timeout=0)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("ATTACH DATABASE ? AS app", (path.as_uri() + "?mode=ro",))
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute("INSERT INTO main.scopes(v) VALUES ('fixture observed')")
                    if not db.in_transaction or db.total_changes != 1:
                        raise AssertionError("expected one pending own-metadata write")
                    captured = _read(db, selection.thread)
                    if after_read is not None:
                        # Fixed test hooks may change custody, never get row data.
                        after_read()
                    with verifier.at_commit(lease, selection):
                        if ({name: file for _, name, file in db.execute("PRAGMA database_list")}
                                != {"main": str(metadata), "app": str(path)}):
                            raise _Refused("wrong opened App")
                        final = _read(db, selection.thread)
                        if final != selection.row or final != captured:
                            raise _Refused("selected workspace stamp changed")
                        current()
                        db.commit()
                        committed = True
                except BaseException:
                    db.rollback()
                    raise
        return captured
    except (_Refused, storage._Changed, OSError, sqlite3.Error):
        # No after-read snapshot, stale metadata, failure fallback or
        # positive receipt is returned. This is not memory zeroization.
        return _WITHHELD_AFTER_COMMIT if committed else None


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or POSIX fixture only")
class CommitGuardTests(unittest.TestCase):
    def setUp(self):
        storage.OwnedSQLiteScopeTests.setUp(self)
        self.selection = _Selection(self.expected, self.thread, self.before[:2])
        self.verifier = _FixtureVerifier()

    privatize = storage.OwnedSQLiteScopeTests.privatize

    def receipts(self):
        with closing(sqlite3.connect(self.metadata.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT v FROM scopes").fetchall()

    def observe(self, lease, *, selection=None, after_read=None, enabled=True):
        return _observe_and_commit(enabled=enabled, verifier=self.verifier, lease=lease,
                                   selection=self.selection if selection is None else selection,
                                   metadata=self.metadata, after_read=after_read)

    def test_default_missing_and_structurally_equal_foreign_lease_deny_before_sql(self):
        self.assertIsNone(_observe_and_commit())
        exact = self.verifier.rotate_to(object(), self.selection)
        foreign = replace(exact)
        self.assertEqual(exact, foreign)
        self.assertIsNot(exact, foreign)
        with patch.object(sqlite3, "connect", side_effect=AssertionError("must not open SQL")):
            self.assertIsNone(self.observe(exact, enabled=False))
            self.assertIsNone(self.observe(exact, enabled=1))
            self.assertIsNone(self.observe(None))
            self.assertIsNone(self.observe(foreign))
        self.assertEqual(self.receipts(), [])

    def test_exact_child_and_durable_selected_workspace_are_both_required(self):
        before = self.app.read_bytes()
        stale = replace(self.selection, row=(b"\0" * 32, self.title))
        changed = replace(self.selection, workspace=replace(self.expected, ids=self.expected.ids[::-1]))
        foreign = self.verifier.rotate_to(object(), changed)
        with patch.object(sqlite3, "connect", side_effect=AssertionError("must not open SQL")):
            self.assertIsNone(self.observe(foreign, selection=changed))
        bogus = self.verifier.rotate_to(object(), stale)
        hooks = []
        self.assertIsNone(self.observe(bogus, selection=stale, after_read=lambda: hooks.append(1)))
        self.assertEqual(hooks, [1])  # Pending metadata + actual readonly snapshot existed.
        self.assertEqual(self.receipts(), [])
        exact = self.verifier.rotate_to(object(), self.selection)
        self.assertEqual(self.observe(exact), self.selection.row)
        self.assertEqual(self.receipts(), [("fixture observed",)])
        self.assertEqual(self.app.read_bytes(), before)

    def test_post_commit_check_error_withholds_output_but_never_claims_rollback(self):
        exact = self.verifier.rotate_to(object(), self.selection)
        anchors = storage._anchors

        @contextmanager
        def report_late_change(*args):
            with anchors(*args) as held:
                yield held
            raise storage._Changed("late test-only close error")

        with patch.object(storage, "_anchors", report_late_change):
            self.assertIs(self.observe(exact), _WITHHELD_AFTER_COMMIT)
        self.assertEqual(self.receipts(), [("fixture observed",)])

    def test_revoke_or_rotate_after_read_discards_snapshot_and_rolls_back(self):
        before = self.app.read_bytes()
        child = object()
        for mode in ("revoke", "rotate-same-child", "rotate-new-child"):
            with self.subTest(mode=mode):
                exact = self.verifier.rotate_to(child, self.selection)
                reached = []

                def after_read():
                    reached.append(mode)
                    if mode == "revoke":
                        self.verifier.revoke()
                    else:
                        new = self.verifier.rotate_to(
                            child if mode == "rotate-same-child" else object(), self.selection)
                        self.assertIsNot(new, exact)

                self.assertIsNone(self.observe(exact, after_read=after_read))
                self.assertEqual(reached, [mode])
                self.assertEqual(self.receipts(), [])
                self.assertEqual(self.app.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
