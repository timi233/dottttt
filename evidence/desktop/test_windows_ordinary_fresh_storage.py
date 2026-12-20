"""Dormant create-only publication: Windows CI and POSIX ordering control."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import mobile_windows_private_workspace as native
from mobile_windows_private_acl import _DIRECTORY
import windows_ordinary_fresh_storage as storage
from windows_launcher import _check_ordinary_database_companions


_SID = "S-1-5-21-3-4-5-1001"


class _PortableOperations:
    """Real disposable files; this is not Windows ACL or move evidence."""

    def __init__(self):
        self.paths = {}

    def create_directory(self, path, _sid):
        Path(path).mkdir(mode=0o700)

    def _open(self, path, flags):
        fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
        self.paths[fd] = Path(path)
        return fd

    def create_file(self, path, _sid):
        return self._open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)

    def open_directory(self, path, *, read_acl):
        return self._open(path, os.O_RDONLY | os.O_DIRECTORY)

    def open_app(self, path):
        return self._open(path, os.O_RDONLY)

    def close(self, fd):
        os.close(fd)
        del self.paths[fd]
        return True

    def identity(self, fd):
        item = os.fstat(fd)
        return item.st_dev, item.st_ino

    def info(self, fd):
        return (_DIRECTORY if self.paths[fd].is_dir() else 0), os.fstat(fd).st_nlink

    def final(self, fd):
        return "\\\\?\\" + str(self.paths[fd])

    def sddl(self, fd):
        flags = "OICI" if self.paths[fd].is_dir() else ""
        return f"O:{_SID}D:P(A;{flags};FA;;;{_SID})"

    def header(self, fd):
        return os.read(fd, 100)

    def open(self, path):
        if not Path(path).exists():
            error = FileNotFoundError("missing fixture file")
            error.winerror = 2
            raise error
        return self.open_app(path)

    def publish(self, staged, final):
        if any(path.is_relative_to(staged) for path in self.paths.values()):
            raise AssertionError("moved before closing child handles")
        if os.path.lexists(final):
            raise FileExistsError("occupied fixture destination")
        Path(staged).rename(final)


class FreshOrdinaryScope(unittest.TestCase):
    def test_no_unconfirmed_path_override_or_non_windows_creation(self):
        with patch.object(storage, "_local_vendor", side_effect=AssertionError("must stay untouched")):
            for confirmation in (None, False, 1, "yes"):
                with self.assertRaisesRegex(ValueError, "explicit Windows"):
                    with storage._open_new_ordinary_storage(confirmed=confirmation):
                        self.fail("unconfirmed workspace")
            with self.assertRaises(TypeError):
                storage._open_new_ordinary_storage(confirmed=True, path="not accepted")
            if os.name != "nt":
                with self.assertRaisesRegex(ValueError, "explicit Windows"):
                    with storage._open_new_ordinary_storage(confirmed=True):
                        self.fail("unexpected platform fallback")


class FreshOrdinaryLifetime(unittest.TestCase):
    def setUp(self):
        is_native = os.name == "nt"
        if is_native:
            runner = os.environ.get("RUNNER_TEMP")
            if (os.environ.get("GITHUB_ACTIONS") != "true" or not runner
                    or Path(gettempdir()).resolve(strict=True) != Path(runner).resolve(strict=True)):
                self.fail("Windows only in disposable hosted temp")
        allocated = Path(self.enterContext(TemporaryDirectory(prefix="ordinary-private-stage-")))
        home = allocated.resolve(strict=True)
        self.assertEqual((home, home.parent), (allocated, Path(gettempdir()).resolve(strict=True)))
        self.profile = home / "profile"
        self.vendor, self.data = self.profile / "Dottttt", self.profile / "Dottttt" / "data"
        if is_native:
            actual = native._NativeCreation()
            self.sid = actual.user_sid()
            actual.create_directory(str(self.profile), self.sid)
            self.enterContext(patch.object(native, "_known_local_data", return_value=str(self.profile)))
            self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}))
        else:
            actual = _PortableOperations()
            self.sid = _SID
            self.profile.mkdir(mode=0o700)
            self.enterContext(patch.object(storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)))
            self.enterContext(patch.object(storage, "_local_vendor", return_value=self.vendor))
            self.enterContext(patch.object(storage, "_local_shape"))
            self.enterContext(patch.object(storage, "_held_creation_parent", new=self._portable_anchor))
            self.enterContext(patch.object(storage, "_held_vendor", new=self._portable_anchor))
            self.addCleanup(lambda: self.assertEqual(actual.paths, {}))
        self.actual = actual
        self.api = Mock(wraps=actual)
        self.enterContext(patch.object(storage, "_NativeCreation", return_value=self.api))
        for target in ("socket.socket", "socket.create_connection", "socket.getaddrinfo",
                       "server.serve", "server.ThreadingHTTPServer", "server.ask_model"):
            self.enterContext(patch(target, side_effect=AssertionError("no service or outside effect")))
        self.enterContext(patch.object(Thread, "start", side_effect=AssertionError("no worker")))
        self.opened = []
        self.real_connect = sqlite3.connect
        self.enterContext(patch.object(sqlite3, "connect", side_effect=self._connect))

    @contextmanager
    def _portable_anchor(self, _api, path, *, checked_close, create_right):
        expected = path.stat()
        self.assertTrue(checked_close)
        self.assertEqual(create_right, 4)

        def review():
            current = path.stat()
            self.assertTrue(path.is_dir())
            self.assertEqual(current.st_ino, expected.st_ino)
            self.assertFalse(current.st_mode & 0o077)

        review()
        yield self.sid, expected.st_dev, review
        review()

    def _connect(self, name, *args, **kwargs):
        conn = self.real_connect(name, *args, **kwargs)
        self.opened.append((Path(name), conn))
        return conn

    def _assert_closed(self, observed):
        for _, conn in observed:
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                _ = conn.in_transaction

    def test_missing_vendor_publishes_complete_storage_then_reopens_exact_final(self):
        self.assertFalse(self.vendor.exists())

        def before_publish(staged, final):
            self.assertFalse(self.data.exists())
            self.assertEqual(Path(final), self.data)
            self.assertTrue(Path(staged).name.startswith(".ordinary-unpublished-"))
            self.assertEqual(len(self.opened), 5)
            self.assertTrue(all(p.parent == Path(staged) for p, _ in self.opened))
            self._assert_closed(self.opened)
            self.assertGreater((Path(staged) / native._APP).stat().st_size, 0)
            self.assertEqual({p.name for p in Path(staged).iterdir()}, {native._APP, native._LEASE})
            self.actual.publish(staged, final)

        self.api.publish.side_effect = before_publish
        with storage._open_new_ordinary_storage(confirmed=True) as (work, assistant, actions):
            self.api.publish.assert_called_once()
            self.assertEqual(len(self.opened), 10)
            self.assertTrue(all(p.parent == self.data for p, _ in self.opened[5:]))
            self.assertEqual([c for _, c in self.opened[5:]],
                             [work.owner, work.core._db, work.db, assistant._db, actions.db])
            self.assertTrue(work.owner.in_transaction)
            self.assertIsNone(work.worker.ident)
            self.assertEqual(assistant.threads(), [])
            row = assistant.new_thread("synthetic ordinary owner")
            self.assertEqual(assistant.threads()[0]["id"], row["id"])
        self._assert_closed(self.opened)
        _check_ordinary_database_companions(self.data)

    def test_existing_data_is_not_opened_written_repaired_or_staged_over(self):
        self.api.create_directory(str(self.vendor), self.sid)
        self.api.create_directory(str(self.data), self.sid)
        original = self.data / native._APP
        original.write_bytes(b"existing synthetic fixture not accessed")
        with self.assertRaises(FileExistsError):
            with storage._open_new_ordinary_storage(confirmed=True):
                self.fail("adopted an existing workspace")
        self.assertEqual(self.opened, [])
        self.api.open_app.assert_not_called()
        self.api.create_file.assert_not_called()
        self.api.publish.assert_not_called()
        self.assertEqual(list(self.vendor.iterdir()), [self.data])
        self.assertEqual(list(self.data.iterdir()), [original])
        self.assertEqual(original.read_bytes(), b"existing synthetic fixture not accessed")

    def test_interrupt_before_main_creation_never_exposes_data_and_retry_does_not_adopt_it(self):
        def fail_main(path, sid):
            if Path(path).name == native._APP:
                self.assertFalse(self.data.exists())
                raise OSError("synthetic interruption before main")
            return self.actual.create_file(path, sid)

        self.api.create_file.side_effect = fail_main
        with self.assertRaisesRegex(OSError, "synthetic interruption"):
            with storage._open_new_ordinary_storage(confirmed=True):
                self.fail("exposed an incomplete workspace")
        self.assertFalse(self.data.exists())
        self.assertEqual(self.opened, [])
        self.api.publish.assert_not_called()
        stage, = tuple(self.vendor.iterdir())
        self.assertTrue(stage.name.startswith(".ordinary-unpublished-"))
        self.assertEqual(list(stage.iterdir()), [stage / native._LEASE])
        self.assertEqual((stage / native._LEASE).read_bytes(), b"")
        self.api.create_file.side_effect = None
        with storage._open_new_ordinary_storage(confirmed=True) as (_work, assistant, _actions):
            self.assertTrue(self.data.exists())
            self.assertEqual(assistant.threads(), [])
        self.assertEqual(list(stage.iterdir()), [stage / native._LEASE])
        self.assertEqual((stage / native._LEASE).read_bytes(), b"")

    def test_final_reacquisition_failure_keeps_published_files_but_opens_no_final_sqlite(self):
        snapshots = []

        def observe_publish(staged, final):
            self.assertFalse(self.data.exists())
            self._assert_closed(self.opened)
            self.actual.publish(staged, final)
            snapshots.append({p.name: p.read_bytes() for p in self.data.iterdir()})

        def deny_final_directory(path, *, read_acl):
            if Path(path) == self.data:
                raise PermissionError("synthetic final handle unavailable")
            return self.actual.open_directory(path, read_acl=read_acl)

        self.api.publish.side_effect = observe_publish
        self.api.open_directory.side_effect = deny_final_directory
        with self.assertRaisesRegex(PermissionError, "final handle unavailable"):
            with storage._open_new_ordinary_storage(confirmed=True):
                self.fail("opened final SQL without final native verification")
        self.assertEqual(len(self.opened), 5)
        self._assert_closed(self.opened)
        self.assertEqual(snapshots, [{p.name: p.read_bytes() for p in self.data.iterdir()}])
        self.api.publish.assert_called_once()

    def test_final_constructor_error_stays_unpublished_and_releases_all_stores(self):
        def fail_stage_actions(path, *args, **kwargs):
            conn = self._connect(path, *args, **kwargs)
            if len(self.opened) == 5:
                def deny(action, table, _column, schema, _trigger):
                    if action == sqlite3.SQLITE_CREATE_TABLE and table == "local_markdown_actions" and schema == "main":
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                conn.set_authorizer(deny)
            return conn

        with patch.object(sqlite3, "connect", side_effect=fail_stage_actions):
            with self.assertRaises(sqlite3.DatabaseError) as failed:
                with storage._open_new_ordinary_storage(confirmed=True):
                    self.fail("published an incomplete workspace")
        self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
        self.assertEqual(len(self.opened), 5)
        self._assert_closed(self.opened)
        self.assertFalse(self.data.exists())
        self.api.publish.assert_not_called()

    def _closed_observation(self):
        values = []
        with storage._open_new_ordinary_storage(confirmed=True, observe_close=values.append) as (_, assistant, _):
            self.assertFalse(values)
            assistant.new_thread("synthetic conversation survives clean close")
        observation, = values
        self._assert_closed(self.opened)
        return observation

    def test_clean_close_returns_one_same_process_reacquisition_without_sqlite_or_writes(self):
        observed = self._closed_observation()
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.data.iterdir()}
        with patch.object(sqlite3, "connect", side_effect=AssertionError("read-only native reopening")):
            self.assertEqual(storage._observe_closed_ordinary_workspace(observed, confirmed=True),
                             "prior_closed_files_reacquired")
            with self.assertRaisesRegex(ValueError, "observation unavailable"):
                storage._observe_closed_ordinary_workspace(observed, confirmed=True)
        self.assertEqual({p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.data.iterdir()}, before)

    def test_unregistered_or_wrong_process_observation_never_checks_current_path(self):
        genuine = self._closed_observation()
        native_calls = self.api.mock_calls[:]
        with patch.object(storage, "_local_vendor", side_effect=AssertionError("unproven observation")), \
             patch.object(storage, "os", SimpleNamespace(name="nt", getpid=lambda: os.getpid() + 1)):
            for observed in (None, storage._ClosedOrdinaryObservation(), genuine):
                with self.assertRaisesRegex(ValueError, "trusted closed ordinary observation"):
                    storage._observe_closed_ordinary_workspace(observed, confirmed=True)
        # No fake proof, path-supplied identity or foreign process fallback.
        self.assertEqual(self.api.mock_calls, native_calls)

    def test_changed_meta_after_closed_observation_cannot_reacquire_proof(self):
        observed = self._closed_observation()
        db = self.data / native._APP
        old = db.stat()
        os.utime(db, ns=(old.st_atime_ns, old.st_mtime_ns + 10_000_000_000))
        after = db.read_bytes(), db.stat().st_mtime_ns
        with patch.object(sqlite3, "connect", side_effect=AssertionError("no new SQLite connection")):
            with self.assertRaisesRegex(ValueError, "files changed after clean close"):
                storage._observe_closed_ordinary_workspace(observed, confirmed=True)
            with self.assertRaisesRegex(ValueError, "observation unavailable"):
                storage._observe_closed_ordinary_workspace(observed, confirmed=True)
        self.assertEqual((db.read_bytes(), db.stat().st_mtime_ns), after)

    def test_aborted_scope_never_reports_clean_close(self):
        values = []
        with self.assertRaisesRegex(RuntimeError, "synthetic interrupted owner"):
            with storage._open_new_ordinary_storage(confirmed=True, observe_close=values.append):
                raise RuntimeError("synthetic interrupted owner")
        self.assertEqual(values, [])
        self._assert_closed(self.opened)
