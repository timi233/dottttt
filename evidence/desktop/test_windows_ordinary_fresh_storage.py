"""Disposable tests for the unactivated ordinary Windows storage lifetime."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from evidence.desktop.test_ordinary_first_write_empty_pair import _disposable_pair
import mobile_windows_private_workspace as native
import windows_ordinary_fresh_storage as storage
from windows_launcher import StartupFailure, _check_ordinary_database_companions


class FreshOrdinaryScope(unittest.TestCase):
    def test_no_unconfirmed_path_override_or_non_windows_creation(self):
        with patch.object(storage, "_local_vendor", side_effect=AssertionError("must stay local and untouched")):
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


    def test_existing_directory_is_never_opened_or_given_to_sqlite(self):
        # Controlled boundary refusal; neither the real profile nor a native
        # ACL is accessed. Production takes this branch on native collision.
        with TemporaryDirectory(prefix="legacy-ordinary-") as allocated:
            vendor = Path(allocated) / "Dottttt"
            existing = vendor / "data"
            existing.mkdir(parents=True)
            db = existing / native._APP
            db.write_bytes(b"unchanged fixture")
            api = Mock()
            api.create_directory.side_effect = FileExistsError("synthetic occupied data")

            @contextmanager
            def reviewed_vendor(target, parent, *, checked_close, create_right):
                self.assertIs(target, api)
                self.assertEqual(parent, vendor)
                self.assertTrue(checked_close)
                self.assertEqual(create_right, 0x4)
                yield "fixture current-user sid", 1, lambda: None

            with patch.object(storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)), \
                 patch.object(storage, "_local_vendor", return_value=vendor), \
                 patch.object(storage, "_local_shape"), \
                 patch.object(storage, "_held_vendor", new=reviewed_vendor), \
                 patch.object(storage, "_NativeCreation", return_value=api), \
                 patch("sqlite3.connect", side_effect=AssertionError("never open an existing store")):
                with self.assertRaises(FileExistsError):
                    with storage._open_new_ordinary_storage(confirmed=True):
                        self.fail("adopted an existing store")
            api.create_directory.assert_called_once_with(str(existing), "fixture current-user sid")
            api.open_directory.assert_not_called()
            api.create_file.assert_not_called()
            self.assertEqual(list(existing.iterdir()), [db])
            self.assertEqual(db.read_bytes(), b"unchanged fixture")


    def test_interrupted_second_file_preserves_detached_lease_and_closes_handles(self):
        with TemporaryDirectory(prefix="unfinished-ordinary-") as allocated:
            vendor = Path(allocated) / "Dottttt"
            vendor.mkdir()
            data = vendor / "data"
            lease = data / native._LEASE
            main = data / native._APP
            api = Mock()
            api.create_directory.side_effect = lambda path, _sid: Path(path).mkdir()
            api.open_directory.return_value = 17
            api.identity.side_effect = lambda handle: (1, handle)
            api.close.return_value = True

            def create_file(path, _sid):
                if Path(path) == main:
                    raise OSError("synthetic interruption before main")
                self.assertEqual(Path(path), lease)
                with lease.open("xb"):
                    pass
                return 21

            @contextmanager
            def reviewed_vendor(*_args, **_kwargs):
                yield "fixture current-user sid", 1, lambda: None

            api.create_file.side_effect = create_file
            with patch.object(storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)), \
                 patch.object(storage, "_local_vendor", return_value=vendor), \
                 patch.object(storage, "_local_shape"), patch.object(storage, "_native_slot_entries"), \
                 patch.object(storage, "_held_vendor", new=reviewed_vendor), \
                 patch.object(storage, "_NativeCreation", return_value=api), \
                 patch("sqlite3.connect", side_effect=AssertionError("never open an unfinished store")):
                with self.assertRaisesRegex(OSError, "synthetic interruption"):
                    with storage._open_new_ordinary_storage(confirmed=True):
                        self.fail("returned partial stores")
            self.assertEqual([call.args[0] for call in api.close.call_args_list], [21, 17])
            self.assertEqual([call.args[0] for call in api.create_file.call_args_list], [str(lease), str(main)])
            self.assertEqual(list(data.iterdir()), [lease])
            self.assertEqual(lease.read_bytes(), b"")
            with self.assertRaisesRegex(StartupFailure, "找不到主数据库"):
                _check_ordinary_database_companions(data)


class FreshOrdinaryLifetime(unittest.TestCase):
    @contextmanager
    def _holder(self):
        if os.name != "nt":
            # Independent POSIX SQLite/order control, not a Windows ACL pass.
            with _disposable_pair() as (db, lease, review):
                yield db, lease, review
            return

        runner = os.environ.get("RUNNER_TEMP")
        if (os.environ.get("GITHUB_ACTIONS") != "true" or not runner
                or Path(gettempdir()).resolve(strict=True) != Path(runner).resolve(strict=True)):
            self.fail("Windows only in disposable hosted temp")
        with TemporaryDirectory(prefix="ordinary-private-storage-") as allocated:
            profile = Path(allocated).resolve(strict=True)
            self.assertEqual(profile, Path(allocated))
            self.assertEqual(profile.parent, Path(runner).resolve(strict=True))
            api = native._NativeCreation()
            api.create_directory(str(profile / "Dottttt"), api.user_sid())
            with patch.object(native, "_known_local_data", return_value=str(profile)), \
                 patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}), \
                 self.native_holder(confirmed=True) as (db, review):
                self.assertEqual(db, profile / "Dottttt" / "data" / native._APP)
                yield db, db.with_name(native._LEASE), review

    def _verify(self, *, fail_last):
        for target in ("socket.socket", "socket.create_connection", "socket.getaddrinfo",
                       "server.serve", "server.ThreadingHTTPServer", "server.ask_model"):
            self.enterContext(patch(target, side_effect=AssertionError("no service or remote effect")))
        self.enterContext(patch.object(Thread, "start", side_effect=AssertionError("no worker")))
        original, opened, stages = sqlite3.connect, [], []
        # Capture the product native holder before the ordinary lifecycle is
        # wrapped with a test boundary. Reuse the real holder on Windows.
        self.native_holder = storage._hold_new_ordinary_pair

        @contextmanager
        def observe_holder(*, confirmed=False):
            self.assertIs(confirmed, True)
            with self._holder() as (db, lease, review):
                self.assertEqual(set(db.parent.iterdir()), {db, lease})
                self.assertEqual((db.stat().st_size, lease.stat().st_size), (0, 0))
                stages.append("guarded")
                try:
                    yield db, review
                finally:
                    # Keep strong references to all SQLite objects. All must
                    # be deterministically closed while native holds are live.
                    for con in opened:
                        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                            _ = con.in_transaction
                    self.assertEqual(len(opened), 5)
                    review()
                    with closing(original(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as rival:
                        rival.execute("BEGIN IMMEDIATE")
                        rival.rollback()
                    _check_ordinary_database_companions(db.parent)
                    stages.append("closed under hold")

        def connect(*args, **kwargs):
            conn = original(*args, **kwargs)
            opened.append(conn)
            if fail_last and len(opened) == 5:
                def deny(action, table, _column, schema, _trigger):
                    if action == sqlite3.SQLITE_CREATE_TABLE and table == "local_markdown_actions" and schema == "main":
                        stages.append("blocked final schema")
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                conn.set_authorizer(deny)
            return conn

        with patch.object(storage, "_hold_new_ordinary_pair", side_effect=observe_holder), \
             patch.object(sqlite3, "connect", side_effect=connect):
            if fail_last:
                with self.assertRaises(sqlite3.DatabaseError) as failed:
                    with storage._open_new_ordinary_storage(confirmed=True):
                        self.fail("partially open stores exposed")
                self.assertEqual(failed.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
            else:
                with storage._open_new_ordinary_storage(confirmed=True) as (work, assistant, actions):
                    self.assertEqual(opened, [work.owner, work.core._db, work.db, assistant._db, actions.db])
                    self.assertTrue(work.owner.in_transaction)
                    self.assertIsNone(work.worker.ident)
                    row = assistant.new_thread("synthetic ordinary owner")
                    self.assertEqual(assistant.threads()[0]["id"], row["id"])
                    stages.append("ordinary stores open")
        self.assertEqual(stages, ["guarded", "blocked final schema" if fail_last else "ordinary stores open",
                                  "closed under hold"])

    def test_opens_and_closes_all_five_stores_inside_the_pair_hold(self):
        self._verify(fail_last=False)

    def test_does_not_publish_partial_stores_if_final_schema_fails(self):
        self._verify(fail_last=True)
