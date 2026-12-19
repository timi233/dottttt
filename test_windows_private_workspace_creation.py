"""Evidence for the explicit opt-in operation, never the real Windows profile."""
from contextlib import closing
from multiprocessing import get_context
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory, gettempdir
from unittest import TestCase, skipUnless
from unittest.mock import patch

import mobile_windows_private_workspace as p


def _stop_before_first_open(profile):
    """Crash only the disposable test child, after publish but before claim.open()."""
    if (os.name != "nt" or not profile.is_absolute() or profile.name != "profile"
            or not profile.parent.name.startswith("unused-dottest-")
            or profile.parent.parent != Path(gettempdir()).resolve(strict=True)
            or str(profile) != os.environ.get("LOCALAPPDATA")):
        raise AssertionError("refused nonfixture profile")
    with patch.object(p, "_known_local_data", return_value=str(profile)), \
            patch.object(socket, "socket", side_effect=AssertionError("network disabled")):
        with p._new_private_workspace_owner(confirmed=True) as claim:
            if type(claim) is not p._PrivateWorkspaceFirstOpen:
                raise AssertionError("no first-open witness")
            # Not an exception: the context managers must not unwind normally.
            os._exit(73)


class PrivateWorkspaceRules(TestCase):
    def test_only_literal_confirmation_without_native_access(self):
        with patch.object(p, "_known_local_data", side_effect=AssertionError("touched")):
            for consent in (None, False, 1, "true"):
                self.assertEqual(p.create_windows_private_workspace(confirmed=consent), "confirmation_required")
            if os.name != "nt":
                self.assertEqual(p.create_windows_private_workspace(confirmed=True), "unsupported_platform")

    def test_vendor_inheritance_cannot_allow_foreign_rename_or_mutation(self):
        sid = "S-1-5-21-3-4-5-1001"
        foreign = "S-1-5-32-545"
        allow = (0x13, 0x1F01FF, sid)
        status = 0x404
        self.assertTrue(p._parent_acl((sid, status, [allow, (0x13, 0x1200A9, foreign)]), sid))
        for denied in (None, (foreign, status, [allow]), (sid, 0x400, [allow]),
                       (sid, status, []), (sid, status, [(0x0B, 0x1F01FF, sid)])):
            self.assertFalse(p._parent_acl(denied, sid))
        for mask in (2, 4, 0x40, 0x100, 0x10000, 0x40000, 0x80000, 0x40000000, 0x10000000):
            self.assertFalse(p._parent_acl((sid, status, [allow, (0, 0x1200A9 | mask, foreign)]), sid))

    def _empty_pair(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        app, lease = root / p._APP, root / p._LEASE
        for file in (app, lease):
            with file.open("xb"):
                pass
        return app, lease

    def test_sqlite_commits_pair_and_rechecks_both_roles(self):
        app, lease = self._empty_pair()
        marker = p._initialize_pair(app, lease, lambda: None)
        self.assertEqual(len(marker), 16)
        p._verify_pair(app, lease, marker, lambda: None)
        with closing(sqlite3.connect(lease, isolation_level=None)) as db:
            db.execute("UPDATE private_workspace_marker SET role='app'")
        with self.assertRaises(ValueError):
            p._verify_pair(app, lease, marker, lambda: None)

    def test_sqlite_never_repairs_existing_pages_with_pair(self):
        app, lease = self._empty_pair()
        with closing(sqlite3.connect(lease, isolation_level=None)) as db:
            db.execute("CREATE TABLE unrelated(x)")
        original = lease.read_bytes()
        with self.assertRaises(ValueError):
            p._initialize_pair(app, lease, lambda: None)
        self.assertEqual(lease.read_bytes(), original)
        self.assertEqual(app.read_bytes(), b"")

    def test_pair_rolls_back_when_lease_insert_fails(self):
        app, lease = self._empty_pair()
        actual_connect = sqlite3.connect

        def connect(*args, **kwargs):
            conn = actual_connect(*args, **kwargs)

            def authorize(operation, table, col, schema, _):
                if (operation, table, schema) == (sqlite3.SQLITE_INSERT, "private_workspace_marker", "lease"):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            conn.set_authorizer(authorize)
            return conn

        with patch.object(p.sqlite3, "connect", side_effect=connect):
            with self.assertRaises(sqlite3.DatabaseError):
                p._initialize_pair(app, lease, lambda: None)
        self.assertEqual((app.read_bytes(), lease.read_bytes()), (b"", b""))


@skipUnless(os.name == "nt", "needs local Windows NTFS")
class NativeWindowsFreshCreation(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="unused-dottest-"))).resolve(strict=True)
        self.assertTrue(self.home.name.startswith("unused-dottest-"))
        self.api = p._NativeCreation()
        # A synthetic KnownFolder root, protected at creation. Vendor below
        # it is purposely ordinary mkdir, with the usual inherited ACL.
        self.profile = self.home / "profile"
        self.api.create_directory(str(self.profile), self.api.user_sid())
        self.vendor = self.profile / "Dottttt"
        self.vendor.mkdir()
        self.slot = self.vendor / p._SLOT
        self.old = self.vendor / "data"
        self.old.mkdir()
        # This is deliberately not a valid SQLite DB. The product action
        # must not inspect it or use it to establish new workspace state.
        (self.old / p._APP).write_bytes(b"old synthetic workspace remains untouched")
        self.addCleanup(lambda: self.assertEqual(
            {item.name: item.read_bytes() for item in self.old.iterdir()},
            {p._APP: b"old synthetic workspace remains untouched"}))
        self.enterContext(patch.object(p, "_known_local_data", return_value=str(self.profile)))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.profile)}))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("network disabled")))

    def test_staged_creation_publishes_once_and_never_adopts_existing(self):
        self.assertEqual(p.create_windows_private_workspace(), "confirmation_required")
        self.assertFalse(self.slot.exists())
        self.assertEqual(p.create_windows_private_workspace(confirmed=True), "created_local_only")
        before = {item.name: item.read_bytes() for item in self.slot.iterdir()}
        self.assertEqual(set(before), {p._APP, p._LEASE})
        self.assertEqual(p.create_windows_private_workspace(confirmed=True), "slot_exists")
        self.assertEqual({item.name: item.read_bytes() for item in self.slot.iterdir()}, before)
        self.assertEqual({item.name for item in self.vendor.iterdir()}, {"data", p._SLOT})

    def test_creator_exit_after_publish_does_not_grant_restart(self):
        child = get_context("spawn").Process(target=_stop_before_first_open, args=(self.profile,))
        child.start()
        try:
            child.join(20)
            self.assertFalse(child.is_alive(), "disposable creator did not exit")
            self.assertEqual(child.exitcode, 73)
        finally:
            if child.is_alive():
                child.kill()
                child.join(5)
            child.close()

        def snapshot():
            return {item.name: item.read_bytes() for item in self.slot.iterdir()}

        before = snapshot()
        self.assertEqual(set(before), {p._APP, p._LEASE})
        for name in before:
            with closing(sqlite3.connect((self.slot / name).as_uri() + "?mode=ro", uri=True,
                                         timeout=0, isolation_level=None)) as db:
                self.assertEqual(db.execute("SELECT name FROM sqlite_schema").fetchall(),
                                 [("private_workspace_marker",)])
        # This process received no creation witness. It must refuse even a
        # fully published slot, without any attempt to open its databases.
        with patch.object(sqlite3, "connect", side_effect=AssertionError("reopened SQLite")):
            with self.assertRaisesRegex(ValueError, "could not be created for first open"):
                with p._new_private_workspace_owner(confirmed=True):
                    self.fail("adopted abandoned first-open witness")
        self.assertEqual(snapshot(), before)
        self.assertEqual({item.name for item in self.vendor.iterdir()}, {"data", p._SLOT})
        # setUp's unconditional cleanup also checks the legacy folder byte-for-byte.

    def test_ordinary_kf_mismatch_prevents_even_a_staging_directory(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.home)}):
            self.assertEqual(p.create_windows_private_workspace(confirmed=True), "workspace_unavailable")
        self.assertEqual({item.name for item in self.vendor.iterdir()}, {"data"})

    def test_failing_between_creation_and_publish_leaves_only_unpublished_island(self):
        with patch.object(p, "_initialize_pair", side_effect=sqlite3.OperationalError("synthetic stop")):
            self.assertEqual(p.create_windows_private_workspace(confirmed=True), "creation_incomplete")
        self.assertFalse(self.slot.exists())
        abandoned, = tuple(self.vendor.glob(".private-unpublished-*"))
        old_stage = {item.name: item.read_bytes() for item in abandoned.iterdir()}
        self.assertEqual(old_stage, {p._APP: b"", p._LEASE: b""})
        self.assertEqual(p.create_windows_private_workspace(confirmed=True), "created_local_only")
        self.assertEqual({item.name: item.read_bytes() for item in abandoned.iterdir()}, old_stage)

    def test_real_no_replace_publish_preserves_a_racing_file(self):
        real = p._NativeCreation.publish

        def collide(api, staged, final):
            self.assertEqual(final, str(self.slot))
            with self.slot.open("xb") as existing:
                existing.write(b"untouched publication collision")
            real(api, staged, final)

        with patch.object(p._NativeCreation, "publish", new=collide):
            self.assertEqual(p.create_windows_private_workspace(confirmed=True), "slot_exists")
        self.assertEqual(self.slot.read_bytes(), b"untouched publication collision")

    def test_reopen_binds_original_publish_identity_not_the_name(self):
        real = p._NativeCreation.publish

        def replaced(api, staged, final):
            real(api, staged, final)
            self.slot.rename(self.vendor / "prior-published-fixture")
            api.create_directory(final, api.user_sid())

        with patch.object(p._NativeCreation, "publish", new=replaced):
            self.assertEqual(p.create_windows_private_workspace(confirmed=True), "creation_incomplete")
        self.assertTrue(self.slot.is_dir())
        self.assertEqual(tuple(self.slot.iterdir()), ())
