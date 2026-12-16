"""Offline ordinary Windows backend startup evidence, not App authorization.

The optional prebinding exists only in this test harness. Real backend,
Workbench, SQLite and (on Windows) NTFS code run with no listening socket.
POSIX runs exercise sequencing and storage logic, not Win32 identity.
"""
from contextlib import ExitStack, closing, redirect_stdout
import io
import os
from pathlib import Path
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore, existing_thread_stamp
from evidence.mobile.test_windows_borrowed_workspace_observation import _ROW, _held_paths, _main
from mobile_windows_app_preflight import _AppNative, _clean_header
from mobile_windows_private_acl import _Native
import server
import test_mobile_windows_owned_sqlite_scope as scope
import windows_launcher


class _OfflineBackendFixture:
    _privatize = scope.OwnedSQLiteScopeTests.privatize

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="offline-backend-"))).resolve()
        self.root = self.home / "Dottttt" / "data"
        self.root.mkdir(parents=True, mode=0o700)
        self._privatize(self.root, directory=True)
        self.app = self.root / scope._APP
        self.lease = self.root / scope._LOCK
        self.effects = []
        for target, member in ((socket, "socket"), (socket, "getaddrinfo"), (socket, "create_connection"),
                               (ssl, "SSLContext"), (server, "ask_model")):
            self.enterContext(patch.object(target, member, side_effect=self._deny))

    def _deny(self, *_args, **_kwargs):
        self.effects.append("unexpected outside effect")
        raise AssertionError("offline fixture attempted an outside effect")

    def _seed(self, mode):
        with closing(AssistantStore(self.app)) as store:
            self.selected = store.new_thread("offline fixture")["id"]
            row = store._db.execute(_ROW, (self.selected,)).fetchone()
            self.stamp = existing_thread_stamp(self.selected, *row)
        if mode != "missing":
            with closing(sqlite3.connect(self.lease, isolation_level=None)) as lease:
                if mode in ("prepared", "stray"):
                    lease.execute("PRAGMA user_version=1")
        if mode != "missing":
            # Discardable fixture provisioning, never performed by the probe.
            with closing(server.Workbench(self.app)), closing(server.MarkdownActions(self.app)):
                pass
        self._privatize(self.app)
        if mode != "missing":
            self._privatize(self.lease)
        if mode == "stray":
            (self.root / (scope._LOCK + "-journal")).write_bytes(b"unreviewed synthetic sidecar")
        baseline = self._manifest()
        self.addCleanup(lambda: self.assertTrue(self._manifest() == baseline, "fixture bytes changed"))
        self.addCleanup(lambda: self.assertEqual(self.effects, []))

    def _manifest(self):
        return {path.name: path.read_bytes() for path in self.root.iterdir()}

    def _bound_connections(self, httpd, opened):
        work, store = httpd.workbench, httpd.assistant.store
        self.assertIs(type(work), server.Workbench)
        self.assertIs(type(store), AssistantStore)
        self.assertIsNone(work.model)
        self.assertTrue(work.worker.is_alive())
        bound = (work.owner, work.db, work.core._db, store._db)
        self.assertEqual(len({id(db) for db in bound}), len(bound))
        for db, label in zip(bound, ("lease", "app", "app", "app")):
            self.assertTrue(any(db is conn and label == purpose for purpose, conn in opened))
        return bound

    def _sample(self, httpd, paths, opened):
        bound = self._bound_connections(httpd, opened)
        work, store = httpd.workbench, httpd.assistant.store
        # The ordinary startup has already started the reminder worker. Only
        # this empty scratch sample may wait for those locks; no live service
        # may be parked or have its callbacks changed based on this fixture.
        with ExitStack() as locked:
            for lock in (work.lock, store._lock):
                self.assertTrue(lock.acquire(timeout=2))
                locked.callback(lock.release)
            self.assertTrue(work.owner.in_transaction)
            self.assertTrue(all(_main(db, path) for db, path in zip(bound, (self.lease, self.app, self.app, self.app))))
            self.assertFalse(store._db.in_transaction)
            paths()
            changes = tuple(db.total_changes for db in bound)
            count = []

            def authorize(operation, table, col, schema, trigger):
                if trigger is None and (operation == sqlite3.SQLITE_SELECT or
                    operation == sqlite3.SQLITE_READ and schema == "main" and table == "assistant_threads"
                    and type(col) is str and col.lower() in ("rowid", "created_at", "id")):
                    return sqlite3.SQLITE_OK
                self.effects.append("unauthorized query")
                return sqlite3.SQLITE_DENY

            db = store._db
            db.set_authorizer(authorize)  # Disposable fixture connection only.
            locked.callback(db.set_authorizer, None)
            db.set_trace_callback(lambda _query: count.append(1))
            locked.callback(db.set_trace_callback, None)
            with closing(db.execute(_ROW, (self.selected,))) as cursor:
                paths()
                rows = cursor.fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(existing_thread_stamp(self.selected, *rows[0]), self.stamp)
                self.assertTrue(work.owner.in_transaction)
            self.assertEqual(count, [1])
            self.assertEqual(tuple(db.total_changes for db in bound), changes)
        return bound

    def _run_backend(self, *, probe=False, after_ready=None):
        self.assertTrue(after_ready is None or probe)
        guarded_paths = None
        timeline, opened, errors = [], [], []
        real_connect, real_serve = sqlite3.connect, server.serve
        backend = windows_launcher.Backend(self.app, 8765)

        def check_owner():
            self.assertIs(current_thread(), backend._thread)

        def connect(db, *args, **kwargs):
            check_owner()
            label = {str(self.lease): "lease", str(self.app): "app"}.get(os.fspath(db))
            if (label is None or (probe and "pinned" not in timeline)
                    or "sample" in timeline or "post-start slot" in timeline or "network-double-done" in timeline):
                self._deny()
            connection = real_connect(db, *args, **kwargs)
            opened.append((label, connection))
            timeline.append(label)
            return connection

        def no_network_loop():
            check_owner()
            # Only the finite test double drains here, after the real on_ready
            # callback. Ordinary serve_forever and the launcher remain unchanged.
            if after_ready is not None:
                self.assertIsNotNone(guarded_paths)
                timeline.append("post-start slot")
                after_ready(backend._server, guarded_paths, opened)
                timeline.append("retired post-start slot")
            timeline.append("network-double-done")

        def offline_http(address, handler):
            check_owner()
            self.assertEqual(address, ("127.0.0.1", 8765))
            self.assertIs(handler, server.Handler)
            timeline.append("constructed HTTP double")
            return SimpleNamespace(
                server_port=8765,
                serve_forever=no_network_loop,
                server_close=lambda: timeline.append("closed HTTP double"),
            )

        def test_serve(db, port, model, model_url, *, on_ready):
            # Not a product hook. Calls the unmodified real server through the
            # same ordinary Backend._run stack after the scratch-only check.
            check_owner()
            self.assertEqual((db, model), (self.app, None))
            timeline.append("capture attempted")
            try:
                with ExitStack() as holds:
                    paths = holds.enter_context(_held_paths(self.root))
                    # Before SQLite opens either file, read only clean rollback
                    # headers; never initialize, open SQLite, or recover one.
                    for file in (self.app, self.lease):
                        with file.open("rb") as stream:
                            if not _clean_header(stream.read(100)):
                                raise scope._Changed("not initialized rollback storage")
                    paths()
                    timeline.append("pinned")
                    bound = ()

                    def ready(httpd):
                        nonlocal bound, guarded_paths
                        if after_ready is None:
                            timeline.append("sample")
                            bound = self._sample(httpd, paths, opened)
                            timeline.append("retired sample")
                        else:
                            bound = self._bound_connections(httpd, opened)
                            guarded_paths = paths
                        on_ready(httpd)

                    real_serve(db, port, model, model_url, on_ready=ready)
                    self.assertEqual(len(bound), 4)
                    for _, connection in opened:
                        with self.assertRaises(sqlite3.ProgrammingError):
                            _ = connection.in_transaction
                    paths()
                    timeline.append("stores closed under guards")
            except (OSError, scope._Changed):
                if "pinned" in timeline:
                    raise
                timeline.append("capture denied")
                raise
            except AssertionError as error:
                errors.append(str(error))
                raise

        with ExitStack() as mocked:
            mocked.enter_context(patch.object(server, "ThreadingHTTPServer", side_effect=offline_http))
            mocked.enter_context(patch.object(sqlite3, "connect", side_effect=connect))
            if probe:
                mocked.enter_context(patch.object(windows_launcher, "serve", side_effect=test_serve))
            else:
                # If this ordinary control attempts the tested native check,
                # do not touch the path or silently turn it into a positive.
                mocked.enter_context(patch.object(_AppNative, "open_directory", side_effect=self._deny))
                mocked.enter_context(patch.object(_Native, "open", side_effect=self._deny))
            mocked.enter_context(redirect_stdout(io.StringIO()))
            # Exact product thread target; use a test timeout, not Backend.start's
            # unbounded get() (there is no real long-running HTTP server here).
            backend._thread.start()
            try:
                result = backend._ready.get(timeout=12)
            finally:
                backend._thread.join(12)
            self.assertFalse(backend._thread.is_alive(), "offline backend did not retire")
        self.assertEqual(errors, [])
        self.assertEqual(self.effects, [])
        return result, timeline


@unittest.skipUnless(os.name in ("nt", "posix"), "Windows NTFS or portable fixture")
class OfflineBackendPrebinding(_OfflineBackendFixture, unittest.TestCase):
    def test_ordinary_backend_default_has_no_prebinding(self):
        self._seed("zero")
        self.assertEqual(self.lease.stat().st_size, 0)
        result, timeline = self._run_backend()
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[:3], ["constructed HTTP double", "lease", "app"])
        self.assertEqual(timeline[2:-2], ["app"] * 4)
        self.assertEqual(timeline[-2:], ["network-double-done", "closed HTTP double"])

    def test_explicit_harness_pins_before_open_and_retires_under_same_owner(self):
        self._seed("prepared")
        result, timeline = self._run_backend(probe=True)
        self.assertEqual(result, 8765)
        self.assertEqual(timeline[:5], ["capture attempted", "pinned", "constructed HTTP double", "lease", "app"])
        self.assertEqual(timeline[4:-5], ["app"] * 4)
        self.assertEqual(timeline[-5:], ["sample", "retired sample", "network-double-done",
                                         "closed HTTP double", "stores closed under guards"])

    def test_missing_lease_refuses_before_start_or_repair(self):
        self._seed("missing")
        self.assertEqual(self._run_backend(probe=True), (None, ["capture attempted", "capture denied"]))

    def test_zero_page_lease_refuses_before_start_or_repair(self):
        self._seed("zero")
        self.assertEqual(self.lease.stat().st_size, 0)
        self.assertEqual(self._run_backend(probe=True), (None, ["capture attempted", "capture denied"]))

    def test_stray_lease_sidecar_refuses_instead_of_recovering_or_deleting(self):
        self._seed("stray")
        self.assertEqual(self._run_backend(probe=True), (None, ["capture attempted", "capture denied"]))


if __name__ == "__main__":
    unittest.main()
