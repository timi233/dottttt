"""Unwired first-write fixture for the ordinary store constructors.

Owns only an internally allocated scratch directory. No installed launcher,
profile resolution, SQLite patch/overlay, listener, phone, model, or grant.
Only the Windows case exercises the native ACL/identity APIs; the POSIX case
is an independent control for constructor, SQLite and failure ordering.
"""
from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from threading import Thread, current_thread
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.desktop.test_fresh_private_workspace_probe import _claim, _fixture_home, _same_sqlite_name
import mobile_windows_private_workspace as creation
import server
from windows_launcher import StartupFailure, _check_ordinary_database_companions


@contextmanager
def _disposable_pair():
    # No caller paths and no way to opt a profile into the experiment.
    native = os.name == "nt"
    if native:
        runner = os.environ.get("RUNNER_TEMP")
        if (os.environ.get("GITHUB_ACTIONS") != "true" or not runner
                or Path(gettempdir()).resolve(strict=True) != Path(runner).resolve(strict=True)):
            raise RuntimeError("requires isolated native Windows CI temp")
    with TemporaryDirectory(prefix="new-slot-") as allocated, ExitStack() as held:
        home = Path(allocated).resolve(strict=True)
        if home != Path(allocated) or home.parent != Path(gettempdir()).resolve(strict=True):
            raise ValueError("unexpected fixture root")
        home_current = held.enter_context(_fixture_home(home))
        vendor = home / "Dottttt"
        data = vendor / "data"
        app, lease = data / creation._APP, data / creation._LEASE
        marked = []
        if native:
            api = creation._NativeCreation()
            sid = api.user_sid()
            api.create_directory(str(vendor), sid)
            owner, volume, vendor_current = held.enter_context(creation._held_vendor(api, vendor))
            if owner != sid:
                raise ValueError("unexpected fixture principal")
            api.create_directory(str(data), sid)
            directory = api.open_directory(str(data), read_acl=True)
            held.callback(creation._checked_close, api, directory)
            marked.append((data, directory, api.identity(directory)))

            for path in (app, lease):
                handle = api.create_file(str(path), sid)
                held.callback(creation._checked_close, api, handle)
                marked.append((path, handle, api.identity(handle)))

            def current():
                home_current()
                creation._native_slot_entries(api, data, marked, sid, volume, vendor_current, clean=False)
        else:
            vendor.mkdir(mode=0o700)
            expected = [_claim(None, held, p, directory=i == 0) for i, p in enumerate((data, app, lease))]

            def current():
                home_current()
                for path, identity in zip((data, app, lease), expected):
                    stat = path.lstat()
                    if (stat.st_dev, stat.st_ino) != identity or stat.st_uid != os.geteuid() or stat.st_mode & 0o077:
                        raise ValueError("fixture identity or mode changed")

        current()
        if set(data.iterdir()) != {app, lease} or app.stat().st_size or lease.stat().st_size:
            raise ValueError("file creation was not exclusive and empty")
        yield app, lease, current
        current()


@unittest.skipUnless(os.name in ("nt", "posix"), "isolated Windows or POSIX fixture")
class OrdinaryFirstWriteEmptyPair(unittest.TestCase):
    def _observe(self, *, deny):
        owner = current_thread()
        for target in ("socket.socket", "socket.getaddrinfo", "socket.create_connection",
                       "server.serve", "server.ThreadingHTTPServer", "server.ask_model"):
            self.enterContext(patch(target, side_effect=AssertionError("unexpected service or network")))
        self.enterContext(patch.object(Thread, "start", side_effect=AssertionError("unexpected worker")))
        real_connect = sqlite3.connect
        opened, ddls, failures, lock_observed = [], [], [], []
        with _disposable_pair() as (app, lease, current):
            self.assertEqual((app.read_bytes(), lease.read_bytes()), (b"", b""))
            names = (lease, app, app, app, app)

            def check_lease():
                self.assertTrue(opened[0].in_transaction)
                with closing(real_connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as contender:
                    try:
                        contender.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError as error:
                        self.assertEqual(error.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                    else:
                        contender.rollback()
                        self.fail("ordinary lease was not held at first App DDL")
                lock_observed.append(True)

            def connect(name, *args, **kwargs):
                self.assertIs(current_thread(), owner)
                i = len(opened)
                self.assertLess(i, len(names))
                self.assertEqual(Path(name), names[i])
                current()
                if i == 0:
                    # Nothing formats either file before the ordinary owner opens.
                    self.assertEqual((app.stat().st_size, lease.stat().st_size), (0, 0))
                elif i == 1:
                    self.assertTrue(opened[0].in_transaction)
                    self.assertEqual(app.stat().st_size, 0)
                conn = real_connect(name, *args, **kwargs)
                try:
                    rows = conn.execute("PRAGMA database_list").fetchall()
                    self.assertEqual([(row[0], row[1]) for row in rows], [(0, "main")])
                    self.assertTrue(_same_sqlite_name(rows[0][2], names[i]))

                    def before_ddl(action, table, _column, schema, trigger):
                        if action != sqlite3.SQLITE_CREATE_TABLE:
                            return sqlite3.SQLITE_OK
                        try:
                            self.assertIs(current_thread(), owner)
                            current()
                            self.assertTrue(opened[0].in_transaction)
                            self.assertEqual((schema, trigger), ("main", None))
                            ddls.append((i, table))
                            if len(ddls) == 1:
                                self.assertEqual((i, table), (1, "batches"))
                                self.assertEqual(app.stat().st_size, 0)
                                check_lease()
                                if deny:
                                    return sqlite3.SQLITE_DENY
                        except BaseException as exc:
                            failures.append(exc)
                            return sqlite3.SQLITE_DENY
                        return sqlite3.SQLITE_OK

                    conn.set_authorizer(before_ddl)
                except BaseException:
                    conn.close()
                    raise
                opened.append(conn)
                return conn

            try:
                with patch.object(sqlite3, "connect", side_effect=connect):
                    if deny:
                        with self.assertRaises(sqlite3.DatabaseError) as blocked:
                            server.Workbench(app, _defer_worker=True)
                        if failures:
                            raise failures[0]
                        self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
                    else:
                        with closing(server.Workbench(app, _defer_worker=True)) as work, \
                             closing(AssistantStore(app)) as store, closing(server.MarkdownActions(app)) as actions:
                            self.assertIsNone(work.worker.ident)
                            self.assertEqual(opened, [work.owner, work.core._db, work.db, store._db, actions.db])
                            record = store.new_thread("synthetic first-write workspace")
                            self.assertEqual(store.threads()[0]["id"], record["id"])
                            current()
            except sqlite3.DatabaseError:
                if failures:
                    raise failures[0]
                raise
            self.assertEqual(lock_observed, [True])
            self.assertEqual(ddls[0], (1, "batches"))
            self.assertEqual(len(opened), 2 if deny else 5)
            for db in opened:
                with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                    _ = db.in_transaction
            current()
            # A fresh contender must see the lease released before guard exit.
            with closing(real_connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0)) as contender:
                contender.execute("BEGIN IMMEDIATE")
                contender.rollback()
            if deny:
                self.assertEqual(ddls, [(1, "batches")])
                self.assertEqual((app.read_bytes(), lease.read_bytes()), (b"", b""))
                with self.assertRaises(StartupFailure):
                    _check_ordinary_database_companions(app.parent)
            else:
                self.assertEqual({i for i, _ in ddls}, {1, 2, 3, 4})
                _check_ordinary_database_companions(app.parent)
            self.assertEqual(set(app.parent.iterdir()), {app, lease})

    def test_zero_byte_pair_first_ordinary_schema_and_all_five_connections(self):
        self._observe(deny=False)

    def test_denied_ordinary_first_schema_closes_before_native_release(self):
        self._observe(deny=True)
