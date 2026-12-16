"""Synthetic selected-workspace ownership counterexamples; no product imports.

Run directly with Python 3.12+. No path, process, provider, or network arguments.
A pipe is only a test synchronizer. It is not native process/role authority.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from multiprocessing import get_context
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unittest


_APP = "assistant.sqlite"
_LOCK = _APP + ".service-lock"
_THREAD = "a" * 32


class _Changed(ValueError):
    pass


def _file_id(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or not info.st_ino
            or not directory and info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise _Changed("unsupported-workspace-identity")
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class _Scope:
    root: Path
    ids: tuple

    @classmethod
    def select(cls, root):
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise _Changed("noncanonical-workspace")
        return cls(root, (_file_id(root, directory=True), _file_id(root / _APP),
                          _file_id(root / _LOCK)))

    def check(self):
        try:
            latest = self.select(self.root)
        except (OSError, _Changed):
            raise _Changed("workspace-identity-changed") from None
        if latest != self:
            raise _Changed("workspace-identity-changed")


def _db(path, mode):
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True,
                           isolation_level=None, timeout=0)


def _row(db):
    return db.execute("SELECT rowid, created_at, title FROM assistant_threads "
                      "WHERE id=? COLLATE BINARY", (_THREAD,)).fetchone()


def _read(scope, *, negative_write=False):
    scope.check()
    with closing(_db(scope.root / _APP, "ro")) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        row = _row(db)
        if negative_write:
            try:
                db.execute("UPDATE assistant_threads SET title='forbidden' WHERE id=?", (_THREAD,))
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_READONLY:
                    raise
            else:
                raise AssertionError("parent App URI let through a write")
        if db.total_changes:
            raise AssertionError("parent changed the App")
        db.rollback()
        scope.check()
        return row


def _storage_only(scope):
    # No sampled SQLite facts (including matching identity and SQLITE_BUSY)
    # can identify the holder or designate a writer for a native product.
    try:
        scope.check()
    except _Changed as error:
        return str(error)
    return "writer-not-attested"


def _increment(db):
    row = _row(db)
    if row[:2] != (1, "fixture-created"):
        raise AssertionError("not the existing selected conversation")
    if db.execute("UPDATE assistant_threads SET title=? WHERE id=? COLLATE BINARY",
                  (str(int(row[2]) + 1), _THREAD)).rowcount != 1:
        raise AssertionError("not exactly one selected row")


def _writer(pipe, scope, *, takes_lock):
    # Fixed synthetic child. Test shape only: it neither receives a native
    # grant nor establishes its OS identity by saying "ready".
    with pipe:
        try:
            scope.check()
            with closing(_db(scope.root / _LOCK, "rw")) as owner:
                if takes_lock:
                    try:
                        owner.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError as error:
                        if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                            raise
                        pipe.send_bytes(b"busy")
                        return
                with closing(_db(scope.root / _APP, "rw")) as app:
                    if app.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                        raise AssertionError("not the writer's rollback DELETE profile")
                    scope.check()
                    pipe.send_bytes(b"ready")
                    try:
                        command = pipe.recv_bytes(16) if pipe.poll(10) else b"stop"
                    except EOFError:
                        return
                    if command != b"write":
                        return
                    scope.check()
                    app.execute("BEGIN IMMEDIATE")
                    scope.check()
                    _increment(app)
                    scope.check()
                    app.commit()
                    if app.total_changes != 1:
                        raise AssertionError("not one synthetic App write")
                    pipe.send_bytes(b"written")
        except _Changed:
            pipe.send_bytes(b"workspace-identity-changed")


@contextmanager
def _launch(scope, *, takes_lock=True):
    ctx = get_context("spawn")
    incoming, outgoing = ctx.Pipe()
    process = ctx.Process(target=_writer, args=(outgoing, scope), kwargs={"takes_lock": takes_lock})
    with incoming, outgoing:
        process.start()
        outgoing.close()
        try:
            yield incoming, process
        finally:
            incoming.close()
            process.join(2)
            if process.is_alive():
                process.kill()
                process.join(3)
            process.close()


class SelectedAppWriterEvidence(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="app-scope-evidence-"))).resolve()
        self.root = self.home / "reviewed"
        self.root.mkdir()
        # Test provisioning is completed and all seed writers are closed
        # before the coordinator or any candidate child starts.
        with closing(sqlite3.connect(self.root / _APP, isolation_level=None)) as db:
            db.execute("CREATE TABLE assistant_threads("
                       "id TEXT PRIMARY KEY,title TEXT NOT NULL,created_at TEXT NOT NULL)")
            db.execute("INSERT INTO assistant_threads VALUES (?, '0', 'fixture-created')", (_THREAD,))
        with closing(sqlite3.connect(self.root / _LOCK)) as db:
            db.execute("CREATE TABLE scratch_lock_header(never_written INTEGER)")
        self.scope = _Scope.select(self.root)

    def take(self, pipe, token):
        self.assertTrue(pipe.poll(10), "test child did not report")
        self.assertEqual(pipe.recv_bytes(64), token)

    def stopped(self, process):
        process.join(10)
        self.assertEqual(process.exitcode, 0)

    def selected(self, title):
        self.assertEqual(_read(self.scope, negative_write=True), (1, "fixture-created", title))

    def test_one_cooperating_writer_and_a_new_launch_after_restart(self):
        for before, after in (("0", "1"), ("1", "2")):
            self.selected(before)
            with _launch(self.scope) as (writer, owned):
                self.take(writer, b"ready")
                self.assertEqual(_storage_only(self.scope), "writer-not-attested")
                with _launch(self.scope) as (rival, refused):
                    self.take(rival, b"busy")
                    self.stopped(refused)
                writer.send_bytes(b"write")
                self.take(writer, b"written")
                self.stopped(owned)
                # Same reviewed identity survives, but a closed test child's
                # previous ready is not evidence of any live writer.
                self.assertFalse(owned.is_alive())
                self.assertEqual(_storage_only(self.scope), "writer-not-attested")
            self.selected(after)

    def test_unknown_busy_holder_and_noncooperating_writer_counterexample(self):
        with _launch(self.scope) as (unknown_to_coordinator, holder):
            self.take(unknown_to_coordinator, b"ready")
            self.selected("0")
            # The coordinator has not been given the holder's launch reference.
            self.assertEqual(_storage_only(self.scope), "writer-not-attested")
            with _launch(self.scope) as (rival, rejected):
                self.take(rival, b"busy")
                self.stopped(rejected)
            # The physically separate service lock is not an App write ACL.
            # An ordinary noncooperating SQLite writer can alter this fixture.
            with _launch(self.scope, takes_lock=False) as (otherwise_untrusted, rogue):
                self.take(otherwise_untrusted, b"ready")
                otherwise_untrusted.send_bytes(b"write")
                self.take(otherwise_untrusted, b"written")
                self.stopped(rogue)
            self.assertTrue(holder.is_alive())
            self.selected("1")
            self.assertEqual(_storage_only(self.scope), "writer-not-attested")
            unknown_to_coordinator.send_bytes(b"stop")
            self.stopped(holder)

    def test_byte_identical_replacement_of_app_or_service_lock_denies(self):
        for name in (_APP, _LOCK):
            with self.subTest(asset=name):
                original = self.root / name
                displaced = self.home / (name + ".old")
                original.rename(displaced)
                shutil.copyfile(displaced, original)
                before = original.read_bytes()
                self.assertEqual(before, displaced.read_bytes())
                self.assertEqual(_storage_only(self.scope), "workspace-identity-changed")
                with self.assertRaisesRegex(_Changed, "workspace-identity-changed"):
                    _read(self.scope)
                # The stale expected identities must refuse in a new child
                # before opening even a writable SQLite service-lock.
                with _launch(self.scope) as (candidate, retired):
                    self.take(candidate, b"workspace-identity-changed")
                    self.stopped(retired)
                self.assertEqual(original.read_bytes(), before)
                original.rename(self.home / (name + ".replacement"))
                displaced.rename(original)
                self.selected("0")

    def test_directory_replacement_denies_even_with_same_two_database_identities(self):
        prior = self.home / "displaced"
        self.root.rename(prior)
        self.root.mkdir()
        for name in (_APP, _LOCK):
            (prior / name).rename(self.root / name)
        self.assertEqual(_Scope.select(self.root).ids[1:], self.scope.ids[1:])
        self.assertEqual(_storage_only(self.scope), "workspace-identity-changed")

    def test_missing_selected_app_never_created_by_restarted_candidate(self):
        missing = self.root / _APP
        missing.rename(self.home / "missing-app")
        self.assertEqual(_storage_only(self.scope), "workspace-identity-changed")
        with _launch(self.scope) as (candidate, retired):
            self.take(candidate, b"workspace-identity-changed")
            self.stopped(retired)
        self.assertFalse(missing.exists())

    @unittest.skipUnless(os.name == "posix", "live rename counterexample is POSIX-only")
    def test_replacement_after_child_ready_blocks_any_original_or_replacement_write(self):
        with _launch(self.scope) as (writer, child):
            self.take(writer, b"ready")
            old = self.home / "original-app"
            (self.root / _APP).rename(old)
            shutil.copyfile(old, self.root / _APP)
            writer.send_bytes(b"write")
            self.take(writer, b"workspace-identity-changed")
            self.stopped(child)
        self.assertEqual((self.root / _APP).read_bytes(), old.read_bytes())
        self.assertEqual(_storage_only(self.scope), "workspace-identity-changed")


if __name__ == "__main__":
    unittest.main()
