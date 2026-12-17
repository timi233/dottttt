"""Disposable negative/positive evidence, not a product restart or a grant.

The only expectation crosses the test launcher as volatile process arguments.
A real application restart has no such expectation and must not adopt files.
"""
from contextlib import closing
from multiprocessing import get_context
import os
from pathlib import Path
import shutil
import socket
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import mobile_windows_private_workspace as p
import server
import test_windows_private_workspace_creation as creation


def _observation(profile, witness):
    if witness is None:
        return ("no_prior_capture", 0)
    if os.name != "nt" or not profile.parent.name.startswith("unused-dottest-") or profile.name != "profile":
        raise AssertionError("not the disposable synthetic KnownFolder")
    reference_sid, reference_volume, identities, marker = witness
    api = p._AppNative()  # Read-only watcher; deliberately no native creation API.
    real_connect = sqlite3.connect
    attempts = []
    vendor = profile / "Dottttt"
    slot = vendor / p._SLOT

    def connect(filename, **kwargs):
        if filename != (slot / p._APP).as_uri() + "?mode=ro":
            raise AssertionError("unexpected SQLite path or write")
        if kwargs != {"uri": True, "timeout": 0, "isolation_level": None}:
            raise AssertionError("unexpected SQLite rights or wait")
        attempts.append(1)
        return real_connect(filename, **kwargs)

    with patch.object(sqlite3, "connect", side_effect=connect),             patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
        try:
            with p._held_vendor(api, vendor) as (sid, volume, recheck):
                if (sid, volume) != (reference_sid, reference_volume):
                    return ("not_same_fixture", len(attempts))
                p._verify_published(api, slot, identities, marker, sid, volume, recheck)
        except (OSError, sqlite3.Error, ValueError):
            return ("not_same_fixture", len(attempts))
    return ("read_only_matches_external_fixture", len(attempts))


def _observe_child(profile, witness, output):
    with output:
        output.send(_observation(profile, witness))


class MarkerIsNotOwnership(TestCase):
    def _pair(self, root):
        app, lease = root / p._APP, root / p._LEASE
        for file in (app, lease):
            with file.open("xb"):
                pass
        return app, lease

    def test_two_valid_markers_cannot_distinguish_entire_pair_copy(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        app, lease = self._pair(root)
        marker = p._initialize_pair(app, lease, lambda: None)
        other = root / "other"
        other.mkdir()
        copy = tuple(other / item.name for item in (app, lease))
        for old, new in zip((app, lease), copy):
            shutil.copyfile(old, new)
        p._verify_pair(*copy, marker, lambda: None)
        self.assertTrue(all(old.read_bytes() == new.read_bytes() for old, new in zip((app, lease), copy)))

    def test_marker_can_be_read_while_real_service_owns_lease(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        app, lease = self._pair(root)
        marker = p._initialize_pair(app, lease, lambda: None)
        with patch.object(socket, "socket", side_effect=AssertionError("network forbidden")):
            with closing(server.Workbench(app, model=None)) as work:
                self.assertTrue(work.owner.in_transaction)
                p._verify_pair(app, lease, marker, lambda: None)
                self.assertTrue(work.owner.in_transaction)
                # Avoid opening and closing raw file FDs in this owner
                # process (POSIX could release its SQLite reservation).
                with closing(sqlite3.connect(lease.as_uri() + "?mode=rw", uri=True, timeout=0,
                                             isolation_level=None)) as rival:
                    with self.assertRaises(sqlite3.OperationalError) as busy:
                        rival.execute("BEGIN IMMEDIATE")
                    self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_no_expectation_does_not_even_open_the_path(self):
        with patch.object(p._AppNative, "__init__", side_effect=AssertionError("opened")):
            self.assertEqual(_observation(None, None), ("no_prior_capture", 0))


@skipUnless(os.name == "nt", "needs local Windows NTFS")
class NativeRestartObservation(TestCase):
    def setUp(self):
        creation.NativeWindowsFreshCreation.setUp(self)

    def _created(self):
        capture = []
        check = p._verify_published

        def record(api, slot, identities, marker, sid, volume, recheck):
            check(api, slot, identities, marker, sid, volume, recheck)
            capture.append((sid, volume, identities, marker))

        with patch.object(p, "_verify_published", new=record):
            self.assertEqual(p.create_windows_private_workspace(confirmed=True), "created_local_only")
        witness, = capture
        return witness  # All native handles from creation already closed.

    def _child(self, witness):
        context = get_context("spawn")
        parent, writer = context.Pipe(duplex=False)
        child = context.Process(target=_observe_child, args=(self.profile, witness, writer))
        with parent, writer:
            child.start()
            writer.close()
            try:
                self.assertTrue(parent.poll(12), "disposable native read-only child timed out")
                result = parent.recv()
            finally:
                child.join(5)
                if child.is_alive():
                    child.kill()
                    child.join(5)
                code = child.exitcode
                child.close()
        self.assertEqual(code, 0)
        return result

    def _snapshot(self):
        return {item.name: item.read_bytes() for item in self.slot.iterdir()}

    def test_separate_native_process_matches_only_external_test_witness(self):
        witness = self._created()
        before = self._snapshot()
        self.assertEqual(self._child(None), ("no_prior_capture", 0))
        self.assertEqual(self._child(witness), ("read_only_matches_external_fixture", 1))
        self.assertEqual(self._snapshot(), before)

    def test_byte_identical_fixed_name_replacement_denies_before_sql(self):
        witness = self._created()
        old = self.slot / p._LEASE
        copy = self.vendor / "disposable-prior-lease"
        before = old.read_bytes()
        old.rename(copy)
        shutil.copyfile(copy, old)
        self.assertEqual(old.read_bytes(), before)
        self.assertEqual(self._child(witness), ("not_same_fixture", 0))
        self.assertEqual(old.read_bytes(), before)

    def test_unreviewed_lease_sidecar_denies_before_sql_without_recovery(self):
        witness = self._created()
        sidecar = self.slot / (p._LEASE + "-journal")
        sidecar.write_bytes(b"synthetic sidecar marker, not a real recovery test")
        before = self._snapshot()
        self.assertEqual(self._child(witness), ("not_same_fixture", 0))
        self.assertEqual(self._snapshot(), before)
