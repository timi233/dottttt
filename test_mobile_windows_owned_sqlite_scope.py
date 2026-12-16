"""Owned SQLite scope integration evidence, not installed process authority.

Uses the real Workbench/service lock and AssistantStore behind a spawned test
child. No server, renderer, TLS, model, credentials, or workspace arguments.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from multiprocessing import get_context
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore, existing_thread_stamp
from mobile_windows_app_preflight import (
    _AppNative, _local_shape, _private_sddl, _reviewed_path,
    preflight_selected_windows_app,
)
from server import Workbench


_APP = "assistant.sqlite"
_LOCK = _APP + ".service-lock"
_TEXT = "synthetic owned writer fixture"


class _Changed(ValueError):
    pass


@dataclass(frozen=True)
class _Expected:
    root: Path
    ids: tuple


@contextmanager
def _anchors(root, expected=None):
    paths = (root, root / _APP, root / _LOCK)
    with ExitStack() as stack:
        if os.name == "nt":
            native = _AppNative()
            drive, _ = _local_shape(str(root))
            if not native.fixed_ntfs(drive):
                raise _Changed("not fixed NTFS")
            user = native.user_sid()

            def open_path(path, directory, closers):
                name = str(path)
                h = (native.open_directory(name, read_acl=True) if directory
                     else native.open_app(name))
                closers.callback(native.close, h)
                _reviewed_path(native, h, name, directory=directory)
                if not _private_sddl(native.sddl(h), user, directory=directory):
                    raise _Changed("unsafe native ACL")
                return h

            def identity(h):
                return native.identity(h)

            def named_identities():
                with ExitStack() as fresh:
                    return tuple(identity(open_path(path, i == 0, fresh)) for i, path in enumerate(paths))
        elif os.name == "posix":
            def open_path(path, directory, closers):
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(path, flags | (os.O_DIRECTORY if directory else 0))
                closers.callback(os.close, fd)
                info = os.fstat(fd)
                shape = stat.S_ISDIR if directory else stat.S_ISREG
                if not shape(info.st_mode) or not directory and info.st_nlink != 1:
                    raise _Changed("unsafe scratch path")
                return fd

            def identity(fd):
                info = os.fstat(fd)
                return info.st_dev, info.st_ino

            def named_identities():
                # Do not open/close extra raw fds in the writer process:
                # close(fd) on the same inode may discard SQLite's fcntl locks.
                ids = []
                for i, path in enumerate(paths):
                    info = path.lstat()
                    shape = stat.S_ISDIR if i == 0 else stat.S_ISREG
                    if not shape(info.st_mode) or i != 0 and info.st_nlink != 1:
                        raise _Changed("named workspace type changed")
                    ids.append((info.st_dev, info.st_ino))
                return tuple(ids)
        else:
            raise _Changed("unsupported host")

        if root != root.resolve(strict=True):
            raise _Changed("uncanonical scratch root")
        held = tuple(open_path(path, i == 0, stack) for i, path in enumerate(paths))
        observed = _Expected(root, tuple(map(identity, held)))
        if (len(set(observed.ids)) != 3 or len({v[0] for v in observed.ids}) != 1
                or expected is not None and expected != observed):
            raise _Changed("selected workspace identity changed")

        def current():
            if tuple(map(identity, held)) != observed.ids or named_identities() != observed.ids:
                raise _Changed("selected workspace identity changed")
        current()
        yield observed, current
        current()


def _scoped_child(pipe, expected, thread, stamp):
    with pipe, patch.object(socket, "socket", side_effect=AssertionError("socket disabled")):
        opened = False
        try:
            with _anchors(expected.root, expected) as (_, current):
                path = expected.root / _APP
                # This is the existing application's owner lock and worker
                # implementation; empty workbench, no provider or server.
                with closing(Workbench(path, model=None)) as work:
                    opened = True
                    with closing(AssistantStore(path)) as store:
                        if (not work.owner.in_transaction
                                or store._db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                                or work.db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"):
                            raise AssertionError("not the known rollback writer")
                        current()
                        pipe.send_bytes(b"parked")
                        try:
                            if not pipe.poll(12) or pipe.recv_bytes(16) != b"write":
                                return
                        except EOFError:
                            return
                        current()
                        with store._expect_existing_mobile_thread(thread, stamp):
                            store.append(thread, "user", _TEXT)
                        current()
                        pipe.send_bytes(b"stored")
                        # Keep the real lease parked while the parent
                        # repeats a contention probe; no further writes.
                        try:
                            if pipe.poll(12):
                                pipe.recv_bytes(16)
                        except EOFError:
                            pass
        except _Changed:
            # Preserve the distinction: no Workbench at all on a stale boot.
            pipe.send_bytes(b"stale-after-open" if opened else b"stale-before-open")
        except ValueError as error:
            if str(error) != "selected app thread is no longer current":
                raise
            pipe.send_bytes(b"thread-changed")


@contextmanager
def _child(expected, thread, stamp):
    ctx = get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(target=_scoped_child, args=(child, expected, thread, stamp))
    with parent, child:
        worker.start()
        child.close()
        try:
            yield parent, worker
        finally:
            parent.close()
            worker.join(2)
            if worker.is_alive():
                worker.kill()
                worker.join(3)
            worker.close()


def _observe(metadata, expected, thread, current, *, probe_write=False):
    current()
    with closing(sqlite3.connect(metadata.as_uri() + "?mode=rw", uri=True,
                                 timeout=0, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        path = expected.root / _APP
        db.execute("ATTACH DATABASE ? AS app", (path.as_uri() + "?mode=ro",))
        if {name: file for _, name, file in db.execute("PRAGMA database_list")} != {
                "main": str(metadata), "app": str(path)}:
            raise AssertionError("not the exact attached paths")
        db.execute("BEGIN IMMEDIATE")
        if probe_write:
            # A test-only UPDATE must fail even before query_only.
            try:
                db.execute("UPDATE app.assistant_threads SET title='not permitted' WHERE id=?", (thread,))
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_READONLY:
                    raise
            else:
                raise AssertionError("reattached the App writable")
        db.execute("PRAGMA query_only=ON")
        current()
        row = db.execute("SELECT rowid,created_at,title FROM app.assistant_threads "
                         "WHERE id=? COLLATE BINARY", (thread,)).fetchone()
        if row is None or db.total_changes or db.execute("PRAGMA query_only").fetchone() != (1,):
            raise AssertionError("incorrect readonly observation")
        # Test-only exact selected synthetic message receipt (no real chat).
        messages = db.execute("SELECT role,text FROM app.assistant_messages WHERE thread_id=?",
                              (thread,)).fetchall()
        db.rollback()
    current()
    return existing_thread_stamp(thread, *row[:2]), row[2], messages


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or POSIX fixture only")
class OwnedSQLiteScopeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="owned-sqlite-scope-"))).resolve()
        self.root = self.home / "selected"
        self.root.mkdir(mode=0o700)
        self.privatize(self.root, directory=True)
        self.app = self.root / _APP
        self.lock = self.root / _LOCK
        # Fixture provisioning is separate from the read-only coordinator role.
        with patch.object(socket, "socket", side_effect=AssertionError("socket disabled")):
            with closing(AssistantStore(self.app)) as app:
                self.thread = app.new_thread("existing selected conversation")["id"]
            with closing(Workbench(self.app, model=None)):
                pass
        self.privatize(self.app)
        self.privatize(self.lock)
        self.metadata = self.home / "coordinator.sqlite"
        with closing(sqlite3.connect(self.metadata)) as db:
            db.execute("CREATE TABLE scopes(v TEXT)")
        with _anchors(self.root) as (selected, current):
            self.expected = selected
            self.before = _observe(self.metadata, selected, self.thread, current)
        self.stamp, self.title, _ = self.before

    def privatize(self, path, *, directory=False):
        if os.name != "nt":
            return
        self.assertTrue(path.is_relative_to(self.home) and path != self.home)
        owner = "*" + _AppNative().user_sid()
        tool = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
        commands = [("/setowner", owner)]
        if directory:
            commands.extend([("/grant:r", owner + ":(OI)(CI)F"), ("/inheritance:r",)])
        for args in commands:
            result = subprocess.run([str(tool), str(path), *args], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, "disposable fixture ACL failed")

    def token(self, pipe, expected):
        self.assertTrue(pipe.poll(12), "child did not report")
        self.assertEqual(pipe.recv_bytes(24), expected)

    def exit(self, worker):
        worker.join(12)
        self.assertEqual(worker.exitcode, 0)

    def lock_is_busy(self):
        # Contention control, not identity or writer proof in isolation.
        with closing(sqlite3.connect(self.lock.as_uri() + "?mode=rw",
                                     timeout=0, uri=True, isolation_level=None)) as rival:
            with self.assertRaises(sqlite3.OperationalError) as caught:
                rival.execute("BEGIN IMMEDIATE")
            self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_actual_workbench_lease_and_same_read_only_workspace(self):
        with _anchors(self.root, self.expected) as (selected, current):
            if os.name == "nt":
                observed = preflight_selected_windows_app(enabled=True, confirmed=True,
                                                          app_path=self.app, thread=self.thread)
                self.assertIsNotNone(observed)
                self.assertEqual(observed.stamp, self.stamp)
            with _child(selected, self.thread, self.stamp) as (pipe, worker):
                self.token(pipe, b"parked")
                before = _observe(self.metadata, selected, self.thread, current, probe_write=True)
                self.assertEqual(before, self.before)
                self.lock_is_busy()
                pipe.send_bytes(b"write")
                self.token(pipe, b"stored")
                self.lock_is_busy()
                while_held = _observe(self.metadata, selected, self.thread, current)
                self.assertEqual(while_held, (self.stamp, self.title, [("user", _TEXT)]))
                pipe.send_bytes(b"close")
                self.exit(worker)
            with closing(sqlite3.connect(self.lock.as_uri() + "?mode=rw", timeout=0,
                                         uri=True, isolation_level=None)) as released:
                released.execute("BEGIN IMMEDIATE")
                released.rollback()
            after = _observe(self.metadata, selected, self.thread, current, probe_write=True)
            self.assertEqual(after, (self.stamp, self.title, [("user", _TEXT)]))
            if os.name == "nt":
                observed = preflight_selected_windows_app(enabled=True, confirmed=True,
                                                          app_path=self.app, thread=self.thread)
                self.assertEqual(observed.stamp, self.stamp)

    def test_byte_identical_replacement_after_release_is_not_the_approved_app_or_lock(self):
        for path in (self.app, self.lock):
            with self.subTest(asset=path.name):
                old = self.home / (path.name + ".old")
                path.rename(old)
                shutil.copyfile(old, path)
                self.privatize(path)
                before = path.read_bytes()
                self.assertEqual(before, old.read_bytes())
                with self.assertRaises(_Changed):
                    with _anchors(self.root, self.expected):
                        self.fail("attached a replacement")
                with _child(self.expected, self.thread, self.stamp) as (pipe, worker):
                    self.token(pipe, b"stale-before-open")
                    self.exit(worker)
                self.assertEqual(path.read_bytes(), before)
                path.rename(self.home / (path.name + ".replacement"))
                old.rename(path)
                with _anchors(self.root, self.expected) as (selected, current):
                    self.assertEqual(_observe(self.metadata, selected, self.thread, current), self.before)

    def test_stale_row_stamp_denies_inside_real_store_even_with_intact_file_identity(self):
        with _anchors(self.root, self.expected) as (selected, current):
            with _child(selected, self.thread, b"\0" * 32) as (pipe, worker):
                self.token(pipe, b"parked")
                pipe.send_bytes(b"write")
                self.token(pipe, b"thread-changed")
                self.exit(worker)
            self.assertEqual(_observe(self.metadata, selected, self.thread, current), self.before)


if __name__ == "__main__":
    unittest.main()
