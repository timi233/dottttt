"""Coordinator rollback evidence following test_mobile_windows_owned_sqlite_scope.

Uses only disposable inherited test fixtures; intentionally attaches a decoy
read-only in one test to prove that an identical SQL row is not custody.
"""
from contextlib import closing
import os
import shutil
import sqlite3
import unittest

from assistant_store import existing_thread_stamp
import mobile_windows_app_preflight as native_app
import test_mobile_windows_owned_sqlite_scope as fixture


def _take(metadata, expected, attachment, thread, row_anchor, current, *, inspect_view=None):
    # Model the product-shaped reservation only: coordinator owns main; App
    # is read-only. The decoy URI is deliberate here, never a product input.
    current()
    with closing(sqlite3.connect(metadata.as_uri() + "?mode=rw", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("ATTACH DATABASE ? AS app", (attachment.as_uri() + "?mode=ro",))
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("INSERT INTO main.scopes(v) VALUES ('fixture pending')")
            if db.total_changes != 1 or not db.in_transaction:
                raise AssertionError("no real reservation to roll back")
            row = db.execute("SELECT rowid, created_at, title FROM app.assistant_threads "
                             "WHERE id=? COLLATE BINARY", (thread,)).fetchone()
            if row is None:
                raise fixture._Changed("selected row missing")
            identity = (existing_thread_stamp(thread, *row[:2]), row[2])
            if inspect_view is not None:
                inspect_view(identity)
            current()
            if {name: file for _, name, file in db.execute("PRAGMA database_list")} != {
                    "main": str(metadata), "app": str(expected.root / fixture._APP)}:
                raise fixture._Changed("unreviewed attachment path")
            if identity != row_anchor:
                raise fixture._Changed("selected row changed")
            db.commit()
        except BaseException:
            db.rollback()
            raise


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or POSIX fixture only")
class CoordinatorRollbackTests(unittest.TestCase):
    # Share provisioning without inheriting another test class's test methods.
    setUp = fixture.OwnedSQLiteScopeTests.setUp
    privatize = fixture.OwnedSQLiteScopeTests.privatize

    def receipt(self):
        with closing(sqlite3.connect(self.metadata.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT v FROM scopes").fetchall()

    def reserve(self, path, current, view=None):
        _take(self.metadata, self.expected, path, self.thread, (self.stamp, self.title),
              current, inspect_view=view)

    def test_identical_unreviewed_attachment_rolls_back_real_coordinator_write(self):
        copy = self.home / "old.sqlite"
        shutil.copyfile(self.app, copy)
        before = self.app.read_bytes()
        self.assertEqual(copy.read_bytes(), before)
        matching_rows = []
        with fixture._anchors(self.root, self.expected) as (_, current):
            with self.assertRaisesRegex(fixture._Changed, "unreviewed attachment path"):
                self.reserve(copy, current, matching_rows.append)
            self.assertEqual(matching_rows, [(self.stamp, self.title)])
            self.assertEqual(self.receipt(), [], "unreviewed App committed coordinator metadata")
            self.reserve(self.app, current)
            self.assertEqual(self.receipt(), [("fixture pending",)])
        self.assertEqual(self.app.read_bytes(), before)
        self.assertEqual(copy.read_bytes(), before)

    def test_live_scope_negative_or_native_sharing_control(self):
        if os.name == "nt":
            self.native_sharing_control()
        else:
            self.posix_replacement_rollback()

    def native_sharing_control(self):
        native = native_app._AppNative()

        def delete_access(path):
            # OPEN_EXISTING only. Ask for DELETE to test sharing, never mark
            # a path for deletion, move it, change ownership, or set its data.
            h = native._open(str(path), 0x10000, 7, None, 3, 0x02200000, None)
            if h in (None, native_app._INVALID_HANDLE):
                return native_app.C.get_last_error()
            native.close(h)
            return 0

        paths = (self.root, self.app, self.lock)
        self.assertEqual([delete_access(path) for path in paths], [0, 0, 0])
        observed = []
        with fixture._anchors(self.root, self.expected) as (_, current):
            self.assertEqual([delete_access(path) for path in paths], [32, 32, 32])
            def while_attached(row):
                self.assertEqual(row, (self.stamp, self.title))
                observed.extend(delete_access(path) for path in paths)

            self.reserve(self.app, current, while_attached)
            self.assertEqual(observed, [32, 32, 32])  # ERROR_SHARING_VIOLATION
        self.assertEqual([delete_access(path) for path in paths], [0, 0, 0])
        self.assertEqual(self.receipt(), [("fixture pending",)])

    def posix_replacement_rollback(self):
        # Rename only: no same-inode open/close while SQLite owns fcntl locks.
        # Prepared same-byte replacement does not need any SQLite API.
        old = self.home / "held.sqlite"
        replacement = self.home / "same-content.sqlite"
        shutil.copyfile(self.app, replacement)
        before = self.app.read_bytes()

        def substitute(row):
            self.assertEqual(row, (self.stamp, self.title))
            self.app.rename(old)
            replacement.rename(self.app)

        with self.assertRaisesRegex(fixture._Changed, "selected workspace identity changed"):
            with fixture._anchors(self.root, self.expected) as (_, current):
                self.reserve(self.app, current, substitute)
        self.assertEqual(self.receipt(), [])
        self.assertEqual(self.app.read_bytes(), before)
        self.assertEqual(old.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
