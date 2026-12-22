"""Real spawned process/SQLite storage admission, never the user's profile.

Linux substitutes native identity/ACL/rename operations; real NTFS portion
only on a disposable hosted Windows test profile. No model/connector/listener.
"""
from contextlib import contextmanager, ExitStack, closing
from multiprocessing import get_context
import ctypes as C
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

import windows_account_workspace_candidate as candidate
import windows_ordinary_fresh_storage as ordinary
import mobile_windows_private_workspace as native
from evidence.desktop.test_windows_ordinary_fresh_storage import _PortableOperations, _SID
from test_ordinary_restart_authority_boundary import _fixture_platform, _PREFIX, _windows_disposable


class _PosixJournal(_PortableOperations):
    def identity(self, h):
        vol, ino = super().identity(h)
        return vol, ino.to_bytes(16, "little")

    def persist(self, fd, data):
        if os.write(fd, data) != len(data):
            raise AssertionError("short fixture write")
        os.fsync(fd)

    # Portable test substitutes the Win32 sharing contract, not NTFS proof.
    new_lease_writer = _PortableOperations.create_file
    open_record = _PortableOperations.open_app


@contextmanager
def _machine(profile):
    with _fixture_platform(profile), ExitStack() as monkey:
        if os.name != "nt":
            api = _PosixJournal()
            monkey.enter_context(mock.patch.object(candidate, "os", SimpleNamespace(name="nt", scandir=os.scandir)))
            monkey.enter_context(mock.patch.object(candidate, "_AccountNative", return_value=api))
        else:
            api = candidate._AccountNative()
            monkey.enter_context(mock.patch.object(candidate, "_AccountNative", return_value=api))
        yield api


def _child(profile, command, reply):
    with reply, _machine(profile) as api, ExitStack() as marks:
        sqlite_open, calls = sqlite3.connect, []
        def counted(path, *args, **kwargs):
            calls.append(Path(path).name)
            return sqlite_open(path, *args, **kwargs)
        marks.enter_context(mock.patch.object(sqlite3, "connect", side_effect=counted))
        if command in ("crash-before-activate", "crash-before-publish"):
            publish = api.publish
            def interrupted(src, dst):
                if Path(dst).name == (candidate._ACTIVE if command == "crash-before-activate" else candidate._SLOT):
                    os._exit(73)  # genuine abrupt process exit after pending was committed; no unwinding.
                return publish(src, dst)
            marks.enter_context(mock.patch.object(api, "publish", side_effect=interrupted))
        select = (candidate.reopen_account_workspace if command == "read" else candidate.enroll_new_account_workspace)
        try:
            with select(confirmed=True) as (work, assistant, _actions):
                assert work.owner.in_transaction and work.worker.ident is None
                if command == "read":
                    rows = [r["id"] for r in assistant.threads()]
                else:
                    rows = [assistant.new_thread("同名 · 合成检查")["id"] for _ in range(2)]
                if command == "crash-after-commit":
                    reply.send(("committed", rows))
                    os._exit(74)  # no graceful storage close; SQLite's saved rows must survive independently.
            reply.send(("ok", rows))
        except (OSError, ValueError, sqlite3.Error):
            reply.send(("denied", calls))


class AccountColdWorkspace(TestCase):
    def setUp(self):
        if os.name == "nt" and not _windows_disposable():
            self.skipTest("Windows requires an isolated approved hosted test profile on temporary NTFS")
        home = Path(self.enterContext(TemporaryDirectory(prefix=_PREFIX))).resolve(strict=True)
        self.profile = home / "profile"
        if os.name == "nt":
            api = native._NativeCreation()
            api.create_directory(str(self.profile), api.user_sid())
        else:
            self.profile.mkdir(mode=0o700)
        self.root = self.profile / candidate._ROOT
        self.slot = self.profile / "Dottttt" / candidate._SLOT
        self.legacy = self.profile / "Dottttt" / "data"
        self.main = self.slot / native._APP
        self.lease = self.slot / native._LEASE
        self.active = self.root / candidate._ACTIVE
        self.pending = self.root / candidate._PENDING

    def run_child(self, action, code=0, response=True):
        ctx = get_context("spawn")
        read, write = ctx.Pipe(duplex=False)
        p = ctx.Process(target=_child, args=(self.profile, action, write))
        with read, write:
            p.start()
            try:
                p.join(40)
                self.assertEqual(p.exitcode, code)
                return read.recv() if response else None
            finally:
                if p.is_alive():
                    p.terminate()
                    p.join(10)
                p.close()

    def fresh(self, *, abrupt=False):
        result, ids = self.run_child("crash-after-commit" if abrupt else "fresh", 74 if abrupt else 0)
        self.assertEqual(result, "committed" if abrupt else "ok")
        self.assertEqual(len(set(ids)), 2)
        return ids

    def test_fresh_enroll_then_genuinely_new_process_reads_two_original_receipts(self):
        originals = self.fresh()
        self.assertEqual(list(self.root.iterdir()), [self.active])
        self.assertFalse(self.legacy.exists())
        status, ids = self.run_child("read")
        self.assertEqual(status, "ok")
        self.assertCountEqual(ids, originals)
        self.assertEqual(self.run_child("fresh"), ("denied", []))

    def test_abrupt_exit_after_committed_rows_independent_reopen_no_reenrollment(self):
        originals = self.fresh(abrupt=True)
        status, ids = self.run_child("read")
        self.assertEqual(status, "ok")
        self.assertCountEqual(ids, originals)

    def test_pending_only_fails_without_opening_sql_or_touching_slot(self):
        self.run_child("crash-before-publish", 73, response=False)
        self.assertTrue(self.pending.is_file())
        self.assertFalse(self.slot.exists())
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertEqual(self.run_child("fresh"), ("denied", []))
        self.assertFalse(self.slot.exists())

    def test_published_but_not_active_is_not_adopted_after_abrupt_exit(self):
        self.run_child("crash-before-activate", 73, response=False)
        before = self.main.read_bytes()
        self.assertTrue(self.pending.is_file())
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertEqual(self.run_child("fresh"), ("denied", []))
        self.assertFalse(self.active.exists())
        self.assertEqual(self.main.read_bytes(), before)

    def test_wrong_byte_identical_primary_and_journal_copy_fail_before_sql(self):
        self.fresh()
        for path, phase in ((self.main, "main"), (self.active, "record")):
            with self.subTest(phase=phase):
                saved = self.profile / ("saved-" + phase)
                path.rename(saved)
                with _machine(self.profile) as api:
                    h = api.create_file(str(path), api.user_sid() if os.name == "nt" else _SID)
                    native._checked_close(api, h)
                path.write_bytes(saved.read_bytes())
                self.assertEqual(self.run_child("read"), ("denied", []))
                path.unlink()
                saved.rename(path)

    def test_active_marker_missing_or_unexpected_sibling_denies_before_sql(self):
        originals = self.fresh()
        self.active.rename(self.pending)
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertEqual(self.run_child("fresh"), ("denied", []))
        self.pending.rename(self.active)
        alien = self.root / "unknown"
        alien.write_bytes(b"synthetic")
        self.assertEqual(self.run_child("read"), ("denied", []))
        alien.unlink()
        status, ids = self.run_child("read")
        self.assertEqual(status, "ok")
        self.assertCountEqual(ids, originals)

    def test_external_lease_no_primary_open_or_repair(self):
        self.fresh()
        with closing(sqlite3.connect(self.lease, isolation_level=None)) as held:
            held.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.run_child("read"), ("denied", [native._LEASE]))

    def test_absent_record_or_occupied_unenrolled_fixed_slot_never_adopted(self):
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertFalse(self.root.exists())
        self.slot.mkdir(parents=True)
        prior = self.slot / native._APP
        prior.write_bytes(b"synthetic legacy sentinel")
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertEqual(self.run_child("fresh"), ("denied", []))
        self.assertFalse(self.root.exists())
        self.assertEqual(prior.read_bytes(), b"synthetic legacy sentinel")

    def test_legacy_ordinary_data_and_file_identity_unchanged_by_enrollment_and_reopen(self):
        with _machine(self.profile) as api:
            sid = api.user_sid() if os.name == "nt" else _SID
            api.create_directory(str(self.legacy.parent), sid)
            api.create_directory(str(self.legacy), sid)
        sample = self.legacy / "assistant.sqlite"
        sample.write_bytes(b"unadopted preexisting legacy bytes")
        before = sample.stat()
        original_ids = self.fresh()
        status, ids = self.run_child("read")
        self.assertEqual(status, "ok")
        self.assertCountEqual(ids, original_ids)
        now = sample.stat()
        self.assertEqual((now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns),
                         (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns))
        self.assertEqual(sample.read_bytes(), b"unadopted preexisting legacy bytes")

    def test_new_lease_excludes_another_win32_writer_and_overlaps_a_real_read_guard(self):
        if os.name != "nt":
            self.skipTest("requires real Win32 share-mode enforcement on disposable NTFS")
        with _machine(self.profile) as api:
            path = self.profile / "only-new-lease-in-disposable-profile"
            with ExitStack() as handles:
                writer = api.new_lease_writer(str(path), api.user_sid())
                handles.callback(native._checked_close, api, writer)
                # Another open requests write with maximum sharing but MUST be
                # refused by the original writer's read-only sharing contract.
                other = api._open(str(path), 0x40000000, 7, None, 3, native._NORMAL_NO_REPARSE, None)
                err = C.get_last_error()
                if other not in (None, native._INVALID_HANDLE):
                    handles.callback(native._checked_close, api, other)
                    self.fail("a competing writer opened the newly created lease")
                self.assertEqual(err, 32)  # ERROR_SHARING_VIOLATION, not an ACL or pathname failure.
                api.persist(writer, candidate._fresh_lease_image())
                pin = api.open_app(str(path))
                handles.callback(native._checked_close, api, pin)
                self.assertEqual(api.identity(pin), api.identity(writer))
                self.assertTrue(candidate._clean_header(api.header(pin)))

    def test_unrecognized_journal_after_exit_remains_untouched_before_sql(self):
        self.fresh()
        raw = self.main.read_bytes()
        journal = self.slot / (native._LEASE + "-journal")
        journal.write_bytes(b"synthetic incomplete journal")
        self.assertEqual(self.run_child("read"), ("denied", []))
        self.assertEqual(journal.read_bytes(), b"synthetic incomplete journal")
        self.assertEqual(self.main.read_bytes(), raw)

    def test_missing_or_truncated_active_does_not_clear_keep_or_rebind_data(self):
        self.fresh()
        original = self.main.read_bytes()
        raw = self.active.read_bytes()
        for invalid in (b"", raw[:-1], raw + b"x", b"X" + raw[1:]):
            with self.subTest(length=len(invalid)):
                self.active.write_bytes(invalid)
                self.assertEqual(self.run_child("read"), ("denied", []))
                self.assertEqual(self.run_child("fresh"), ("denied", []))
                self.assertEqual(self.main.read_bytes(), original)
                self.assertEqual(self.active.read_bytes(), invalid)

    def test_unconfirmed_or_missing_runtime_touches_no_native_or_ordinary_state(self):
        with mock.patch.object(ordinary, "_local_vendor", side_effect=AssertionError("no profile read")):
            for enter in (candidate.enroll_new_account_workspace, candidate.reopen_account_workspace):
                for choice in (None, False, 1, "yes"):
                    with self.assertRaises(ValueError), enter(confirmed=choice):
                        self.fail("nonliteral confirmation admitted")
                if os.name != "nt":
                    with self.assertRaises(ValueError), enter(confirmed=True):
                        self.fail("not Windows")
