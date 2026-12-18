"""Disposable-only fresh-workspace feasibility. No product API or launch switch.

Caller-controlled paths, production ownership, real transport and a durable
trusted workspace locator are deliberately out of scope. The only retained
witness is held by the test process, across two short backend lifetimes.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes as C
from ctypes import wintypes as W
from multiprocessing import get_context
import os
from pathlib import Path, PureWindowsPath
import shutil
import socket
import sqlite3
import ssl
import stat
from tempfile import TemporaryDirectory, gettempdir
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.desktop import test_windows_offline_backend_prebinding as base
from mobile_windows_app_preflight import _AppNative, _clean_header, _local_shape, _reviewed_path
from mobile_windows_private_acl import _bind, _INVALID_HANDLE, _private_sddl
import server
import test_mobile_windows_owned_sqlite_scope as scope


_CREATE_NEW = 1
_READ_WRITE_CONTROL = 0x80000000 | 0x40000000 | 0x00020000
_SHARE_READ_WRITE = 1 | 2
_NORMAL_NO_REPARSE = 0x80 | 0x00200000


class _Security(C.Structure):
    _fields_ = [("length", W.DWORD), ("descriptor", C.c_void_p), ("inherit", W.BOOL)]


@contextmanager
def _attributes(api, directory):
    # Disposable Windows test: protected owner-only inheritance at creation,
    # never icacls or a repair pass over an existing directory.
    decode = _bind(C.WinDLL("advapi32", use_last_error=True),
                   "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                   W.BOOL, W.LPCWSTR, W.DWORD, C.POINTER(C.c_void_p), C.c_void_p)
    user, inheritance = api.user_sid(), "OICI" if directory else ""
    descriptor = C.c_void_p()
    try:
        if not decode(f"O:{user}D:P(A;{inheritance};FA;;;{user})", 1, C.byref(descriptor), None):
            raise C.WinError(C.get_last_error())
        yield _Security(C.sizeof(_Security), descriptor.value, False)
    finally:
        if descriptor:
            api._free(descriptor)


def _claim(api, stack, path, *, directory=False):
    if api is None:
        if directory:
            path.mkdir(mode=0o700)
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        flags |= os.O_DIRECTORY | os.O_RDONLY if directory else os.O_RDWR | os.O_CREAT | os.O_EXCL
        h = os.open(path, flags, 0o600)
        stack.callback(os.close, h)
        item = os.fstat(h)
        if (item.st_uid != os.geteuid() or item.st_mode & 0o077
                or not directory and (item.st_size or item.st_nlink != 1)):
            raise ValueError("not private new fixture")
        return item.st_dev, item.st_ino

    with _attributes(api, directory) as attrs:
        if directory:
            mkdir = _bind(C.WinDLL("kernel32", use_last_error=True), "CreateDirectoryW",
                          W.BOOL, W.LPCWSTR, C.POINTER(_Security))
            if not mkdir(str(path), C.byref(attrs)):
                raise C.WinError(C.get_last_error())
            h = api.open_directory(str(path), read_acl=True)
        else:
            # GENERIC_READ | GENERIC_WRITE | READ_CONTROL, CREATE_NEW.
            # Share read/write for SQLite; never share delete or inherit.
            h = api._open(str(path), _READ_WRITE_CONTROL, _SHARE_READ_WRITE, C.byref(attrs),
                          _CREATE_NEW, _NORMAL_NO_REPARSE, None)
            if h in (None, _INVALID_HANDLE):
                raise C.WinError(C.get_last_error())
        stack.callback(api.close, h)
    _reviewed_path(api, h, str(path), directory=directory)
    if not _private_sddl(api.sddl(h), api.user_sid(), directory=directory):
        raise ValueError("unexpected scratch ACL")
    return api.identity(h)


@contextmanager
def _fixture_home(home):
    # Pin the freshly allocated temp root before creating either synthetic
    # workspace. On Windows this also rejects nonlocal volumes and reparse
    # points in the ancestry, using the same native checks as _held_paths.
    if not home.name.startswith("new-slot-") or not home.is_absolute():
        raise scope._Changed("disposable fixture root required")
    with ExitStack() as held:
        if os.name == "nt":
            api = _AppNative()
            drive, parts = _local_shape(str(home))
            if not api.fixed_ntfs(drive):
                raise scope._Changed("disposable fixed NTFS required")
            prefix, entries = Path(drive), []
            for part in (None, *parts):
                if part is not None:
                    prefix /= part
                h = api.open_directory(str(prefix), read_acl=False)
                held.callback(api.close, h)
                entries.append((h, str(prefix), api.identity(h)))

            def current():
                for h, name, expected in entries:
                    _reviewed_path(api, h, name, directory=True)
                    if api.identity(h) != expected:
                        raise scope._Changed("disposable fixture ancestry changed")
        else:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(home, flags)
            held.callback(os.close, fd)
            owned = os.fstat(fd)

            def current():
                item = home.lstat()
                if (not stat.S_ISDIR(item.st_mode) or item.st_uid != os.geteuid()
                        or item.st_mode & 0o077
                        or (item.st_dev, item.st_ino) != (owned.st_dev, owned.st_ino)):
                    raise scope._Changed("disposable fixture root changed")
        current()
        yield current
        current()


def _same_sqlite_name(actual, expected):
    # sqlite3_db_filename gives a VFS-absolute filename, not the input URI.
    # Windows may present slash-separated DOS paths for URI attachments.
    # Normalize only slash style, never case, relative/extended paths or
    # filesystem aliases. The held native identities are checked separately.
    if type(actual) is not str:
        return False
    if os.name == "nt":
        actual = actual.replace("/", "\\")
        return PureWindowsPath(actual).is_absolute() and actual == str(expected)
    return actual == str(expected)


def _joined(stack, connect, app, lease, mode):
    db = stack.enter_context(closing(connect(app.as_uri() + "?mode=" + mode, timeout=0,
                                             isolation_level=None, uri=True)))
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("ATTACH DATABASE ? AS lease", (lease.as_uri() + "?mode=" + mode,))
    opened = db.execute("PRAGMA database_list").fetchall()
    if ([(seq, schema) for seq, schema, _ in opened] != [(0, "main"), (2, "lease")]
            or not all(_same_sqlite_name(row[2], expected) for row, expected in zip(opened, (app, lease)))
            or any(db.execute(f"PRAGMA {name}.journal_mode").fetchone() != ("delete",)
                   for name in ("main", "lease"))):
        raise scope._Changed("unexpected scratch databases")
    return db


def _prior_owner(expected, up, stop):
    # True independent PID, no socketpair or shared sqlite descriptor.
    with patch.object(socket, "socket", side_effect=AssertionError("socket disabled")):
        with scope._anchors(expected.root, expected) as (_, current):
            with closing(server.Workbench(expected.root / scope._APP)) as work:
                current()
                if work.owner.in_transaction:
                    up.set()
                    if not stop.wait(30):
                        raise TimeoutError("fixture owner deadline")
                if not work.owner.in_transaction:
                    raise AssertionError("owner retired too early")


@skipUnless(os.name in ("nt", "posix"), "Windows NTFS or POSIX fixture required")
class FreshWorkspace(base._OfflineBackendFixture, TestCase):
    def setUp(self):
        # No path from the caller or the environment may select a working
        # profile. The prior synthetic desktop remains byte-identical.
        parent = Path(gettempdir()).resolve(strict=True)
        allocated = Path(self.enterContext(TemporaryDirectory(prefix="new-slot-", dir=parent)))
        self.home = allocated.resolve(strict=True)
        if (str(allocated) != str(self.home) or allocated.is_symlink()
                or not self.home.is_dir()):
            raise scope._Changed("temporary fixture is not a canonical local directory")
        self.home_current = self.enterContext(_fixture_home(self.home))
        self.effects = []
        for target, member in ((socket, "socket"), (socket, "getaddrinfo"), (socket, "create_connection"),
                               (ssl, "SSLContext"), (server, "ask_model")):
            self.enterContext(patch.object(target, member, side_effect=self._deny))
        previous = self.home / "simulated-installed" / "data"
        previous.mkdir(parents=True, mode=0o700)
        with closing(server.Workbench(previous / scope._APP)), closing(AssistantStore(previous / scope._APP)) as app:
            app.new_thread("synthetic previous desktop")
        self.assertEqual((previous / scope._LOCK).stat().st_size, 0)
        before = {p.name: p.read_bytes() for p in previous.iterdir()}
        self.addCleanup(lambda: self.assertTrue({p.name: p.read_bytes() for p in previous.iterdir()} == before))
        self.addCleanup(lambda: self.assertEqual(self.effects, []))
        self.root = self.home / "private-slot"
        self.app, self.lease = self.root / scope._APP, self.root / scope._LOCK

    def _disposable(self):
        self.home_current()
        slot = self.home / "private-slot"
        if tuple(map(str, (self.root, self.app, self.lease))) != tuple(
                map(str, (slot, slot / scope._APP, slot / scope._LOCK))):
            raise scope._Changed("only the exact disposable workspace is allowed")

    def _create(self, *, confirmed=False, race=None, fault=False):
        if confirmed is not True:
            return None
        self._disposable()
        api = _AppNative() if os.name == "nt" else None
        with ExitStack() as held:
            identities = [_claim(api, held, self.root, directory=True)]
            for file in (self.app, self.lease):
                if file == race:  # simulate a winner between mkdir and CREATE_NEW
                    with file.open("xb") as other:
                        other.write(b"unrelated")
                identities.append(_claim(api, held, file))
            expected = scope._Expected(self.root, tuple(identities))
            pristine = held.enter_context(base._held_paths(self.root))
            _, current = held.enter_context(scope._anchors(self.root, expected))
            marker = os.urandom(16)  # correlation only, never proof or a key
            with ExitStack() as bootstrap:
                pristine()
                db = _joined(bootstrap, sqlite3.connect, self.app, self.lease, "rw")
                current()
                # SQLite may allocate page one in memory at BEGIN itself.
                if any(db.execute(f"PRAGMA {name}.page_count").fetchone() != (0,)
                       for name in ("main", "lease")):
                    raise scope._Changed("not pristine")
                # After BEGIN the transaction may create its own rollback journals.
                pristine()
                db.execute("BEGIN IMMEDIATE")
                try:
                    for schema, role in (("main", "app"), ("lease", "lease")):
                        if db.execute(f"SELECT 1 FROM {schema}.sqlite_schema LIMIT 1").fetchone() is not None:
                            raise scope._Changed("not pristine")
                        db.execute(f"CREATE TABLE {schema}.scratch_workspace("
                                   "slot INTEGER PRIMARY KEY CHECK(slot=1),"
                                   "marker BLOB NOT NULL CHECK(length(marker)=16),"
                                   "role TEXT NOT NULL CHECK(role IN ('app','lease')))")
                        db.execute(f"INSERT INTO {schema}.scratch_workspace VALUES(1,?,?)", (marker, role))
                        if fault:
                            raise InterruptedError("between app and lease")
                    current()
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
            current()
            return expected, marker

    def _start(self, receipt, *, occupied=False):
        self._disposable()
        expected, marker = receipt
        connect, original = sqlite3.connect, base._held_paths
        observations = []

        @contextmanager
        def before_open(root):
            with original(root) as paths, scope._anchors(root, expected) as (_, current):
                for file in (self.app, self.lease):
                    with file.open("rb") as stream:
                        if not _clean_header(stream.read(100)):
                            raise scope._Changed("uninitialized")
                with ExitStack() as bootstrap:
                    db = _joined(bootstrap, connect, self.app, self.lease, "ro")
                    db.execute("PRAGMA query_only=ON")
                    db.execute("BEGIN")
                    for schema, role in (("main", "app"), ("lease", "lease")):
                        rows = db.execute(f"SELECT slot,marker,role FROM {schema}.scratch_workspace LIMIT 2").fetchall()
                        if rows != [(1, marker, role)]:
                            raise scope._Changed("pair mismatch")
                    db.rollback()
                paths()
                current()
                yield paths
                current()

        def owner(httpd, paths, opened):
            # The original Workbench owner thread only. No SELECT on the
            # ordinary AssistantStore; its synchronous busy wait is unrelated.
            work = httpd.workbench
            self.assertTrue(work.owner.in_transaction)
            self.assertEqual(work.owner.execute("PRAGMA busy_timeout").fetchone()[0], 0)
            row = work.owner.execute("SELECT slot,marker,role FROM scratch_workspace").fetchall()
            self.assertEqual([tuple(r) for r in row], [(1, marker, "lease")])
            paths()
            with closing(connect(self.lease.as_uri() + "?mode=rw", uri=True, timeout=0,
                                 isolation_level=None)) as rival:
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    rival.execute("BEGIN IMMEDIATE")
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            observations.append(work.owner.in_transaction)

        with patch.object(base, "_held_paths", new=before_open):
            result, timeline = self._run_backend(probe=True, after_ready=owner)
        if result is not None:
            self.assertFalse(occupied)
            self.assertEqual(observations, [True])
            self.assertEqual(timeline[-1], "stores closed under guards")
            # Both reservations are obtainable again only after the real
            # runtime has retired. Verify actual app schema, not just a lock.
            with ExitStack() as retired:
                released = _joined(retired, connect, self.app, self.lease, "rw")
                released.execute("BEGIN IMMEDIATE")
                self.assertEqual(released.execute("SELECT count(*) FROM main.assistant_threads").fetchone(), (0,))
                self.assertEqual(released.execute("SELECT count(*) FROM main.workbench_tasks").fetchone(), (0,))
                for schema, role in (("main", "app"), ("lease", "lease")):
                    row = released.execute(f"SELECT marker,role FROM {schema}.scratch_workspace").fetchall()
                    self.assertEqual(row, [(marker, role)])
                released.rollback()
        else:
            self.assertEqual(observations, [])
            if occupied:
                self.assertEqual(timeline[:4], ["capture attempted", "pinned", "constructed HTTP double", "lease"])
                self.assertNotIn("app", timeline)
            else:
                self.assertEqual(timeline, ["capture attempted", "capture denied"])
        return result

    def test_windows_filename_only_allows_separator_spelling_difference(self):
        expected = PureWindowsPath("C:/temp/new-slot-test/private-slot/assistant.sqlite")
        with patch.object(os, "name", "nt"):
            self.assertTrue(_same_sqlite_name(str(expected), expected))
            self.assertTrue(_same_sqlite_name(expected.as_posix(), expected))
            for reported in (expected.as_uri(), "assistant.sqlite", str(expected).upper(),
                             str(expected.parent / "." / "copy.sqlite"),
                             expected.as_posix().replace("private-slot", "../private-slot")):
                self.assertFalse(_same_sqlite_name(reported, expected))

    def test_nonfixture_path_refused_before_workbench_or_creation(self):
        old_app = self.home / "simulated-installed" / "data" / scope._APP
        self.app = old_app
        with self.assertRaises(scope._Changed):
            self._create(confirmed=True)
        with self.assertRaises(scope._Changed):
            self._start(None)
        self.assertFalse(self.root.exists())

    def test_cancellation_existing_root_and_preexisting_file_refused(self):
        for consent in (None, False, 1, "yes"):
            self.assertIsNone(self._create(confirmed=consent))
            self.assertFalse(self.root.exists())
        with self.assertRaises(FileExistsError):
            self._create(confirmed=True, race=self.lease)
        self.assertEqual(self.lease.read_bytes(), b"unrelated")
        self.assertEqual(self.app.stat().st_size, 0)
        with self.assertRaises(FileExistsError):
            self._create(confirmed=True)
        self.app.unlink()
        self.lease.unlink()

    def test_app_race_stops_before_lease(self):
        with self.assertRaises(FileExistsError):
            self._create(confirmed=True, race=self.app)
        self.assertEqual(self.app.read_bytes(), b"unrelated")
        self.assertFalse(self.lease.exists())
        self.app.unlink()

    def test_interrupted_pair_is_not_repaired_or_adopted(self):
        with self.assertRaises(InterruptedError):
            self._create(confirmed=True, fault=True)
        self.assertEqual((self.app.stat().st_size, self.lease.stat().st_size), (0, 0))
        with self.assertRaises(FileExistsError):
            self._create(confirmed=True)
        self.assertEqual(set(self.root.iterdir()), {self.app, self.lease})

    def test_live_lease_blocks_a_rival_and_releases_across_restarts(self):
        receipt = self._create(confirmed=True)
        self.assertGreater(self.lease.stat().st_size, 0)
        self.assertEqual(self._start(receipt), 8765)
        initial = self._manifest()
        self.assertEqual(self._start(receipt), 8765)
        self.assertTrue(initial == self._manifest())

    def test_preexisting_live_owner_denies_second_backend_before_runtime_app_open(self):
        receipt = self._create(confirmed=True)
        ctx = get_context("spawn")
        up, stop = ctx.Event(), ctx.Event()
        child = ctx.Process(target=_prior_owner, args=(receipt[0], up, stop))
        child.start()
        try:
            self.assertTrue(up.wait(20))
            self.assertIsNone(self._start(receipt, occupied=True))
            self.assertTrue(child.is_alive())
        finally:
            stop.set()
            child.join(5)
            if child.is_alive():
                child.kill()
                child.join(5)
            code = child.exitcode
            child.close()
        self.assertEqual(code, 0)
        self.assertEqual(self._start(receipt), 8765)

    def test_app_and_lease_witnesses_are_not_interchangeable(self):
        receipt = self._create(confirmed=True)
        with closing(sqlite3.connect(self.app, isolation_level=None)) as db:
            db.execute("UPDATE scratch_workspace SET role='lease'")
        self.assertIsNone(self._start(receipt))

    def test_changed_marker_refuses_before_workbench(self):
        receipt = self._create(confirmed=True)
        with closing(sqlite3.connect(self.lease, isolation_level=None)) as db:
            db.execute("UPDATE scratch_workspace SET marker=zeroblob(16)")
        self.assertIsNone(self._start(receipt))

    def _replace(self, path):
        receipt = self._create(confirmed=True)
        old = path.with_suffix(".old")
        path.rename(old)
        shutil.copyfile(old, path)
        self.assertTrue(path.read_bytes() == old.read_bytes())
        self.assertIsNone(self._start(receipt))

    def test_byte_identical_app_replacement_is_not_the_same_owner(self):
        self._replace(self.app)

    def test_byte_identical_lease_replacement_is_not_the_same_owner(self):
        self._replace(self.lease)
