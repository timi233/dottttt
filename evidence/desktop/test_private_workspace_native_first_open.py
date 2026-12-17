"""Disposable first-open guards and the rejected through-rename alternative.

Exact hosted Windows evidence showed MoveFileExW error 5 while the staged
directory's children remained open. Verify the rejection explicitly; the
distinct same-call final guard does not carry references through rename.
No launch flag, product route, phone grant or durable restart identity.
"""
from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import socket
import sqlite3
import ssl
from threading import Thread, current_thread
from time import monotonic_ns
import unittest
from unittest.mock import patch

from assistant_api import ROOT
from evidence.desktop import test_fresh_private_workspace_probe as fresh
from evidence.desktop import test_windows_offline_backend_prebinding as base
from mobile_windows_app_preflight import _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _private_sddl
import mobile_windows_private_workspace as creation
import server
import test_mobile_windows_owned_sqlite_scope as scope
import test_windows_private_workspace_creation as provision_fixture


@contextmanager
def _phase(events, name):
    """Record only a fixed operation label and numeric error, not OS paths."""
    events.append((name, "entered"))
    try:
        yield
    except (OSError, ValueError, sqlite3.Error) as error:
        values = (getattr(error, "winerror", None), getattr(error, "errno", None),
                  getattr(error, "sqlite_errorcode", None))
        events.append((name, type(error).__name__, *(n if type(n) is int else None for n in values)))
        raise
    else:
        events.append((name, "returned"))


class _FirstOpen:
    """Internal witness, not authorization on disk or a transport credential."""

    def __init__(self, app, current, now=monotonic_ns):
        # Only called by the disposable harness while it holds verified native
        # objects. This is not a boundary against arbitrary in-process Python.
        self._app, self._current, self._now = app, current, now
        self._deadline = now() + 1_000_000_000
        self._owner, self._pid = current_thread(), os.getpid()
        self._state = "new"

    def retire(self):
        self._state, self._current = "retired", None

    @contextmanager
    def consume(self, app):
        if (self._owner is not current_thread() or self._pid != os.getpid()
                or self._state != "new"):
            raise scope._Changed("claim not available in this owner")
        # Any owner-side attempt is final, even if compare, timeout, custody
        # recheck or backend construction fails. No delayed retry or reopen.
        self._state = "used"
        check = self._current
        try:
            if type(app) is not type(self._app) or str(app) != str(self._app) or self._now() >= self._deadline:
                raise scope._Changed("wrong or expired first-open claim")
            check()
            if self._now() >= self._deadline:
                raise scope._Changed("custody confirmation expired")
            yield check
        finally:
            self.retire()


class _OfflineNewWorkspace(base._OfflineBackendFixture):
    def _serve_new(self, capture, *, fail_workbench=False):
        real_paths = base._held_paths
        first, entered, finished = [], [], []

        @contextmanager
        def guarded(root):
            self.assertEqual(root, self.root)
            self.assertIsNot(current_thread(), self.test_thread)
            with ExitStack() as custody:
                token = capture(custody, real_paths)
                if type(token) is not _FirstOpen:
                    raise scope._Changed("creation status cannot authorize first open")
                custody.callback(token.retire)
                first.append(token)
                with token.consume(self.app) as current:
                    try:
                        entered.append(current_thread())
                        yield current
                    finally:
                        # Guard recheck is native metadata only. Exercise the
                        # same witness through successful and failed shutdown.
                        current()
                        finished.append(current_thread())

        def ready(httpd, current, opened):
            bound = self._bound_connections(httpd, opened)
            self.assertEqual([label for label, _ in opened], ["lease"] + ["app"] * 4)
            self.assertTrue(bound[0].in_transaction)
            self.assertIsNone(getattr(httpd, "desktop_outbound_owner", None))
            with closing(self.real_connect(self.lease.as_uri() + "?mode=rw", uri=True,
                                           isolation_level=None, timeout=0)) as other:
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    other.execute("BEGIN IMMEDIATE")
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            current()
            row = httpd.assistant.handle("POST", ROOT + "/threads", {"title": "created once offline"})
            self.assertEqual(row["title"], "created once offline")
            current()

        self.test_thread, self.real_connect = current_thread(), sqlite3.connect
        with ExitStack() as patches:
            patches.enter_context(patch.object(base, "_held_paths", guarded))
            if fail_workbench:
                patches.enter_context(patch.object(server, "Inbox", side_effect=sqlite3.OperationalError(
                    "synthetic Inbox construction failed")))
            result, timeline = self._run_backend(probe=True, after_ready=ready)
        if first:
            self.assertEqual(entered, finished)
            self.assertIs(first[0]._owner, entered[0])
            self.assertEqual(first[0]._state, "retired")
            with self.assertRaises(scope._Changed):
                with first[0].consume(self.app):
                    self.fail("retired witness operated")
        if result is not None:
            self.assertEqual(timeline[-1], "stores closed under guards")
        if fail_workbench and first:
            self.assertNotIn("app", timeline)
            with closing(self.real_connect(self.lease.as_uri() + "?mode=rw", uri=True,
                                           isolation_level=None, timeout=0)) as rival:
                rival.execute("BEGIN IMMEDIATE")
                rival.rollback()
        return result, timeline


@unittest.skipUnless(os.name == "posix", "portable disposable store proof")
class PortableFirstOpen(_OfflineNewWorkspace, unittest.TestCase):
    setUp = fresh.FreshWorkspace.setUp
    _disposable = fresh.FreshWorkspace._disposable
    _create = fresh.FreshWorkspace._create

    def create(self, custody, real_paths):
        def held_claim(api, _inner, path, **options):
            return original_claim(api, custody, path, **options)

        def join(stack, _connect, app, lease, mode):
            return original_join(stack, self.real_connect, app, lease, mode)

        original_join, original_claim = fresh._joined, fresh._claim
        with patch.object(base, "_held_paths", real_paths), patch.object(fresh, "_joined", join), \
                patch.object(fresh, "_claim", held_claim):
            witness, _ = self._create(confirmed=True)
        checked = custody.enter_context(real_paths(self.root))
        _, matches = custody.enter_context(scope._anchors(self.root, witness))

        def current():
            self._disposable()
            checked()
            matches()

        return _FirstOpen(self.app, current)

    def test_real_backend_offline_first_write_and_forged_status_rejected(self):
        result, _ = self._serve_new(self.create)
        self.assertEqual(result, 8765)
        before = self._manifest()
        self.assertEqual(self._serve_new(lambda *_: "created_local_only"),
                         (None, ["capture attempted", "capture denied"]))
        self.assertEqual(self._manifest(), before)

    def test_actual_backend_failure_releases_lock_and_cannot_reopen(self):
        self.assertIsNone(self._serve_new(self.create, fail_workbench=True)[0])
        self.assertEqual(self._serve_new(self.create), (None, ["capture attempted", "capture denied"]))

    def test_true_ordinary_path_not_selectable(self):
        self.root = self.home / "simulated-installed" / "data"
        self.app, self.lease = self.root / scope._APP, self.root / scope._LOCK
        self.assertEqual(self._serve_new(self.create), (None, ["capture attempted", "capture denied"]))


class FirstOpenScope(unittest.TestCase):
    def test_diagnostics_record_only_phase_and_codes_and_preserve_failure(self):
        events = []
        sentinel = OSError(13, "synthetic potentially sensitive path")
        sentinel.winerror = 5
        with self.assertRaises(OSError) as error:
            with _phase(events, "MoveFileExW_no_replace"):
                raise sentinel
        self.assertIs(error.exception, sentinel)
        with _phase(events, "verify_pair"):
            pass
        self.assertEqual(events, [("MoveFileExW_no_replace", "entered"),
                                  ("MoveFileExW_no_replace", "PermissionError", 5, 13, None),
                                  ("verify_pair", "entered"), ("verify_pair", "returned")])

    def setUp(self):
        self.app = Path("this-path-is-never-opened")
        self.epoch = 0
        self.checks = []

    def new(self, current=None):
        return _FirstOpen(self.app, current or (lambda: self.checks.append(current_thread())),
                          now=lambda: self.epoch)

    def denial(self, claim, path):
        with self.assertRaises(scope._Changed):
            with claim.consume(path):
                self.fail("denied claim entered")

    def test_cross_thread_disallowed_then_same_owner_only_once(self):
        claim = self.new()
        denied = []

        def foreign():
            try:
                with claim.consume(self.app):
                    denied.append(False)
            except scope._Changed:
                denied.append(True)

        worker = Thread(target=foreign)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual((denied, self.checks), ([True], []))
        with claim.consume(self.app):
            self.denial(claim, self.app)
        self.denial(claim, self.app)
        self.assertEqual(self.checks, [current_thread()])

    def test_wrong_root_or_late_attempt_consumes_claim(self):
        first = self.new()
        self.denial(first, self.app.with_name("another-root"))
        self.denial(first, self.app)
        second = self.new()
        self.epoch = 1_000_000_000
        self.denial(second, self.app)
        self.epoch = 0
        self.denial(second, self.app)
        self.assertEqual(self.checks, [])

    def test_expiry_during_recheck_and_native_error_retire_claim(self):
        def late():
            self.epoch = 1_000_000_000

        self.denial(self.new(late), self.app)

        def bad():
            raise OSError("synthetic metadata read failed")

        self.epoch = 0
        claim = self.new(bad)
        with self.assertRaisesRegex(OSError, "synthetic"):
            with claim.consume(self.app):
                self.fail("fault entered")
        self.denial(claim, self.app)


@unittest.skipUnless(os.name == "nt", "requires actual fixed NTFS")
class NativePublishFirstOpen(_OfflineNewWorkspace, unittest.TestCase):
    def setUp(self):
        provision_fixture.NativeWindowsFreshCreation.setUp(self)
        self.root, self.app, self.lease = self.slot, self.slot / creation._APP, self.slot / creation._LEASE
        self.effects, self.events, self.diagnostics = [], [], []
        for target, member in ((socket, "getaddrinfo"), (socket, "create_connection"),
                               (ssl, "SSLContext"), (server, "ask_model")):
            self.enterContext(patch.object(target, member, side_effect=self._deny))

    def _bridge_open(self, stack, path):
        # Attributes/security only, not SEEK/READ/WRITE. Share delete *only*
        # for this bounded identity bridge across the required rename. The
        # subsequent operating guard never shares delete.
        handle = self.api._open(str(path), 0x00020080, 7, None, 3, 0x02200000, None)
        if handle in (None, _INVALID_HANDLE):
            raise OSError("cannot acquire rename bridge")
        stack.callback(self.api.close, handle)
        return handle

    def capture(self, custody, real_paths):
        _, volume, parent_current = custody.enter_context(creation._held_vendor(self.api, self.vendor))
        init, verify = creation._initialize_pair, creation._verify_published
        native_publish = creation._NativeCreation.publish

        def traced(name, run):
            def observe(*args, **opts):
                with _phase(self.diagnostics, name):
                    return run(*args, **opts)
            return observe
        with ExitStack() as bridge:
            carried, result = [], []

            def initialized(app, lease, current):
                self.assertEqual((app.name, lease.name), (creation._APP, creation._LEASE))
                self.assertEqual(app.parent.parent, self.vendor)
                self.assertTrue(app.parent.name.startswith(".private-unpublished-"))
                for i, path in enumerate((app.parent, app, lease)):
                    h = self._bridge_open(bridge, path)
                    _reviewed_path(self.api, h, str(path), directory=i == 0)
                    carried.append((h, self.api.identity(h)))
                self.events.append("bridge acquired under staging guard")
                return traced("initialize_pair", init)(app, lease, current)

            def published(api, slot, expected, marker, sid, published_volume, parent):
                self.assertEqual(slot, self.root)
                self.assertEqual((len(expected), expected, published_volume),
                                 (3, tuple(identity for _, identity in carried), volume))
                # Original live native references must themselves name the
                # published directory and two files, not just read back a
                # possibly copied marker. Then pin the no-delete final paths.
                for i, (path, (h, identity)) in enumerate(zip((slot, self.app, self.lease), carried)):
                    with _phase(self.diagnostics, ("bridge_final_dir", "bridge_final_app", "bridge_final_lease")[i]):
                        _reviewed_path(self.api, h, str(path), directory=i == 0)
                        self.assertEqual(self.api.identity(h), identity)
                        self.assertTrue(_private_sddl(self.api.sddl(h), sid, directory=i == 0))
                with _phase(self.diagnostics, "pin_final"):
                    checked = custody.enter_context(real_paths(slot))
                    _, matches = custody.enter_context(scope._anchors(slot, scope._Expected(slot, expected)))
                traced("verify_published_unchanged", verify)(api, slot, expected, marker, sid, published_volume, parent)

                def current():
                    parent_current()
                    checked()
                    matches()

                result.append(_FirstOpen(self.app, current))
                self.events.append("final no-delete guards bound to originals")

            with ExitStack() as traced_calls:
                for owner, name, wrapper in (
                        (creation, "_initialize_pair", initialized),
                        (creation, "_verify_published", traced("enter_final_verify", published)),
                        (creation, "_verify_headers", traced("verify_headers", creation._verify_headers)),
                        (creation, "_verify_pair", traced("verify_pair", creation._verify_pair)),
                        (creation._NativeCreation, "publish", traced("MoveFileExW_no_replace", native_publish)),
                        (sqlite3, "connect", self.real_connect)):
                    traced_calls.enter_context(patch.object(owner, name, wrapper))
                status = creation.create_windows_private_workspace(confirmed=True)
            self.events.append(status)
        # Outcome is not sufficient. The actual callback must have delivered
        # the exact internally held witness, and native verification must not
        # have failed after callback returns.
        return result[0] if len(result) == 1 and status == "created_local_only" else None

    def _expect_rejected_child_handles(self):
        self.assertEqual(self._serve_new(self.capture), (None, ["capture attempted", "capture denied"]),
                         (self.events, self.diagnostics))
        self.assertEqual(self.events, ["bridge acquired under staging guard", "creation_incomplete"])
        self.assertEqual([entry for entry in self.diagnostics if entry[1] == "returned"],
                         [("initialize_pair", "returned"), ("verify_headers", "returned"),
                          ("verify_pair", "returned")])
        self.assertEqual(self.diagnostics[-2:], [("MoveFileExW_no_replace", "entered"),
                                                ("MoveFileExW_no_replace", "PermissionError", 5, 13, None)])
        self.assertFalse(self.slot.exists(), "failed rename must not publish or start a workspace")

    def test_child_references_prevent_rename_and_do_not_start_backend(self):
        self._expect_rejected_child_handles()

    def test_explicit_fresh_create_after_rejection_does_not_adopt_staging(self):
        self._expect_rejected_child_handles()
        abandoned, = self.vendor.glob(".private-unpublished-*")
        before = {item.name: item.read_bytes() for item in abandoned.iterdir()}
        self.assertEqual(set(before), {creation._APP, creation._LEASE})
        # This is a separate explicit call, not fallback within the failure.
        self.assertEqual(creation.create_windows_private_workspace(confirmed=True), "created_local_only")
        self.assertEqual({item.name: item.read_bytes() for item in abandoned.iterdir()}, before)
        self.assertTrue(self.slot.is_dir())

    def test_forged_status_cannot_start_even_if_published_files_look_valid(self):
        self.assertEqual(creation.create_windows_private_workspace(confirmed=True), "created_local_only")
        before = self._manifest()
        self.assertEqual(self._serve_new(lambda *_: "created_local_only"),
                         (None, ["capture attempted", "capture denied"]))
        self.assertTrue(before == self._manifest())
