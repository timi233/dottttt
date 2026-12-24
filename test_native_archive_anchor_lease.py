"""Actual Unix descriptors in fresh private fixtures. No archive IO/product wiring."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from ordinary_native_text_owner import (
    NativeArchiveAnchorLost, NativeArchiveAnchorRefused, NativeWorkspacePin,
)


@unittest.skipUnless(sys.platform in ("linux", "darwin") and os.geteuid() != 0
                     and os.geteuid() == os.getuid(), "unprivileged Unix descriptor fixture")
class NativeArchiveAnchorLease(unittest.TestCase):
    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = parent / "workspace"
        self.home.mkdir(mode=0o700)
        self.db = self.home / "fixture.sqlite"
        self.db.touch(mode=0o600)
        self.pin = NativeWorkspacePin(self.db)
        self.addCleanup(self.pin.close)

    def test_duplicate_is_private_directory_cloexec_exact_origin_and_scope_closes(self):
        calls = []
        original = os.dup
        def observe(fd):
            calls.append((fd, os.fstat(fd)))
            return original(fd)
        with patch("ordinary_native_text_owner.os.dup", side_effect=observe):
            with self.pin.archive_anchor_lease() as (cap, path):
                self.assertEqual(path, str(self.home))
                self.assertNotEqual(cap, self.pin._dir)
                self.assertNotEqual(cap, self.pin._file)
                self.assertTrue(os.path.samestat(os.fstat(cap), self.home.stat()))
                self.assertFalse(os.get_inheritable(cap))
                self.assertEqual(len(calls), 1)
                self.assertTrue(stat.S_ISDIR(calls[0][1].st_mode))
                self.assertFalse((self.home / "archives").exists())
                # Non-blocking admission also prevents lease-to-lease deadlock.
                with self.assertRaises(NativeArchiveAnchorRefused):
                    with self.pin.archive_anchor_lease():
                        self.fail("second simultaneous lease")
        with self.assertRaises(OSError):
            os.fstat(cap)
        self.assertTrue(self.pin.current())

    def test_close_cannot_interleave_or_reuse_pin_fds_until_consumer_exits(self):
        started, done = Event(), Event()
        def close():
            started.set()
            self.pin.close()
            done.set()
        thread = Thread(target=close, daemon=True)
        with self.pin.archive_anchor_lease() as (cap, path):
            thread.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(done.wait(.2))
            self.assertTrue(os.path.samestat(os.fstat(cap), Path(path).stat()))
        self.assertTrue(done.wait(2))
        thread.join(2)
        self.assertFalse(self.pin.current())
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("closed pin")

    def test_replacement_before_acquisition_is_terminal(self):
        old = self.home / "saved.sqlite"
        self.db.rename(old)
        self.db.touch(mode=0o600)
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("database changed")
        self.db.unlink()
        old.rename(self.db)
        self.assertFalse(self.pin.current())
        self.assertIsNotNone(self.pin._dir)

    def test_retargeting_origin_and_shared_mode_never_admits(self):
        self.home.chmod(0o750)
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("shared directory")
        self.home.chmod(0o700)
        self.assertFalse(self.pin.current())

    def test_read_only_private_workspace_is_valid_pin_but_not_export_lease(self):
        self.home.chmod(0o500)
        self.assertTrue(self.pin.current())
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("only exact owner-private 0700 can be borrowed")
        self.home.chmod(0o700)
        self.assertTrue(self.pin.current())
        with self.pin.archive_anchor_lease() as (cap, _):
            self.assertTrue(stat.S_ISDIR(os.fstat(cap).st_mode))

    def test_renamed_workspace_is_not_retargetable_by_mutating_public_path(self):
        new = self.home.with_name("moved")
        self.home.rename(new)
        self.pin.path = new / self.db.name
        with self.assertRaises(NativeArchiveAnchorRefused):
            with self.pin.archive_anchor_lease():
                self.fail("the same inode at a different path is not authority")
        self.assertFalse(self.pin.current())

    def test_replacement_during_scope_reports_unconfirmed_and_never_revives(self):
        old = self.home.with_name("prior")
        with self.assertRaises(NativeArchiveAnchorLost):
            with self.pin.archive_anchor_lease() as (cap, _):
                self.home.rename(old)
                self.home.mkdir(mode=0o700)
                self.db.touch(mode=0o600)
                self.assertTrue(os.path.samestat(os.fstat(cap), old.stat()))
        with self.assertRaises(OSError):
            os.fstat(cap)
        self.db.unlink()
        self.home.rmdir()
        old.rename(self.home)
        self.assertFalse(self.pin.current())

    def test_consumer_exception_also_ends_scope(self):
        with self.assertRaisesRegex(ValueError, "fixture abort"):
            with self.pin.archive_anchor_lease() as (cap, _):
                raise ValueError("fixture abort")
        with self.assertRaises(OSError):
            os.fstat(cap)
        self.assertTrue(self.pin.current())

    def test_reused_borrowed_number_is_not_closed_as_if_it_were_directory(self):
        file = self.home / "another.synthetic"
        safe = os.open(file, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        self.addCleanup(os.close, safe)
        with self.assertRaises(NativeArchiveAnchorLost):
            with self.pin.archive_anchor_lease() as (cap, _):
                # Explicitly violate the trusted consumer contract to prove
                # defensive behavior: never close this substituted regular fd.
                os.close(cap)
                os.dup2(safe, cap, inheritable=False)
                self.addCleanup(os.close, cap)
        self.assertTrue(stat.S_ISREG(os.fstat(cap).st_mode))
        self.assertFalse(self.pin.current())

    def test_real_sqlite_writer_lock_remains_after_child_and_directory_release(self):
        script = """import os,sqlite3,sys
fd=int(sys.argv[1]); path=sys.argv[2]; expected=sys.argv[3]
if fd>=3 and not os.path.samestat(os.fstat(fd),os.stat(expected)): sys.exit(5)
with sqlite3.connect(path,timeout=0,isolation_level=None) as db:
    try: db.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY: sys.exit(0)
        raise
    else:
        db.rollback()
        sys.exit(1)
"""
        def probe(cap=-1):
            return subprocess.run([sys.executable, "-IB", "-c", script,
                                   str(cap), str(self.db), str(self.home)],
                                  pass_fds=(cap,) if cap>=3 else (), timeout=10).returncode

        # Open SQLite only after pin creation; its pin outlives this connection.
        with closing(sqlite3.connect(self.db, timeout=0, isolation_level=None)) as db:
            db.execute("CREATE TABLE t (k TEXT)")
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(probe(), 0)
            with self.pin.archive_anchor_lease() as (cap, _):
                self.assertEqual(probe(cap), 0)
            self.assertEqual(probe(), 0)
            db.rollback()
            self.assertEqual(probe(), 1)
