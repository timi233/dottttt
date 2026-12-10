import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

import file_watch
from file_watch import FileWatch, MAX_BYTES, WatchUnavailable


def private_write(path, data=b"baseline"):
    with path.open("wb") as f:
        f.write(data)
    path.chmod(0o600)


class TestFileWatchPlatform(unittest.TestCase):
    def test_unsupported_platform_is_inert(self):
        with patch.object(file_watch.sys, "platform", "win32"), patch.object(file_watch.os, "open") as opened:
            with self.assertRaisesRegex(WatchUnavailable, "only on Linux"):
                FileWatch("/any/ignored/sqlite")
        opened.assert_not_called()


@unittest.skipUnless(file_watch._linux(), "requires Linux private file/mount semantics")
class TestLocalFileWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.db = self.base / "workspace.sqlite"
        self.db.touch(mode=0o600)
        self.watch = FileWatch(self.db)
        self.addCleanup(self.watch.close)
        self.selected = self.watch.folder / "plan.txt"

    def ready(self, *, data=b"first private text"):
        self.watch.prepare_folder()
        private_write(self.selected, data)
        return self.watch.arm(self.selected.name)

    def test_no_activation_or_read_just_by_construction_or_preparation(self):
        with patch.object(self.watch, "_snapshot") as probe:
            self.assertFalse(self.watch.folder.exists())
            self.assertIsNone(self.watch.active_rule())
            self.assertEqual(self.watch.poll(), {"status": "inactive"})
            f = self.watch.prepare_folder()
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o700)
            private_write(self.selected)
            self.assertEqual(self.watch.poll(), {"status": "inactive"})
            self.assertEqual(self.watch.list_receipts(), [])
        probe.assert_not_called()

    def test_invalid_names_are_rejected_before_any_probe(self):
        bad = [
            ".", "..", "../plan.txt", "./plan.txt", str(self.selected), "sub/plan.txt",
            r"sub\plan.txt", r"C:\secret.txt", "plan.txt:ads", " plan.txt", "plan.txt ",
            "PLAN.txt", "plan.TXT", "😀.txt", ".hidden.txt", "a..txt", "a.pdf",
            "nul.txt", "com1.csv", "lpt0.log", "con.json", "aux.tsv", "prn.md",
        ]
        with patch.object(self.watch, "_snapshot") as probe:
            for name in bad:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    self.watch.arm(name)
            probe.assert_not_called()

    def test_missing_snapshot_never_arms(self):
        self.watch.prepare_folder()
        with self.assertRaisesRegex(WatchUnavailable, "snapshot"):
            self.watch.arm(self.selected.name)
        self.assertIsNone(self.watch.active_rule())

    def test_quiet_baseline_single_receipt_and_idempotent_ack(self):
        rule = self.ready()
        another = self.watch.folder / "other.txt"
        private_write(another)
        with self.assertRaisesRegex(WatchUnavailable, "Stop the current"):
            self.watch.arm(another.name)
        self.assertEqual(self.watch.poll()["status"], "unchanged")
        self.assertEqual(self.watch.list_receipts(), [])
        private_write(another, b"changed but not selected")
        self.assertEqual(self.watch.poll()["status"], "unchanged")
        secret = b"Different text whose content must not be exposed"
        private_write(self.selected, secret)
        self.assertEqual(self.watch.poll()["status"], "confirming")
        changed = self.watch.poll()
        expected = {"status", "receipt_id", "rule_id", "filename", "revision", "observed_ns"}
        self.assertEqual(set(changed), expected)
        self.assertEqual(changed["status"], "changed")
        self.assertEqual(changed["rule_id"], rule["rule_id"])
        self.assertEqual(changed["revision"], 1)
        self.assertNotIn(secret.decode(), str(changed))
        self.assertNotIn(secret, self.db.read_bytes())
        self.assertEqual(self.watch.poll()["status"], "unchanged")
        unread = self.watch.list_receipts()
        self.assertEqual(len(unread), 1)
        self.assertIsNone(unread[0]["acknowledged_ns"])
        receipt_id = changed["receipt_id"]
        self.assertTrue(self.watch.ack(receipt_id))
        recorded = self.watch.list_receipts(rule_id=rule["rule_id"], unread_only=False)
        self.assertTrue(self.watch.ack(receipt_id))
        self.assertEqual(self.watch.list_receipts(rule_id=rule["rule_id"], unread_only=False), recorded)
        self.assertEqual(self.watch.list_receipts(), [])
        self.assertFalse(self.watch.ack(uuid.uuid4().hex))

    def test_candidates_and_receipts_persist_without_duplicates_on_restart(self):
        rule = self.ready()
        private_write(self.selected, b"retained revision")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.watch.close()
        with FileWatch(self.db) as next_process:
            self.assertEqual(next_process.active_rule()["rule_id"], rule["rule_id"])
            self.assertEqual(next_process.poll()["status"], "changed")
            self.assertEqual(len(next_process.list_receipts()), 1)
        with FileWatch(self.db) as after_receipt:
            self.assertEqual(after_receipt.poll()["status"], "unchanged")
            self.assertEqual(len(after_receipt.list_receipts()), 1)
            self.assertTrue(after_receipt.stop(rule["rule_id"]))
        with FileWatch(self.db) as after_stop:
            with patch.object(after_stop, "_snapshot") as probe:
                self.assertEqual(after_stop.poll()["status"], "inactive")
                probe.assert_not_called()
            self.assertEqual(len(after_stop.list_receipts()), 1)

    def test_each_distinct_transition_once_and_candidate_invalidated_by_miss(self):
        self.ready(data=b"version A")
        private_write(self.selected, b"transient")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.selected.unlink()
        self.assertEqual(self.watch.poll()["status"], "unavailable")
        self.assertEqual(self.watch.list_receipts(), [])
        private_write(self.selected, b"version B")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.assertEqual(self.watch.poll()["status"], "changed")
        private_write(self.selected, b"version A")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.assertEqual(self.watch.poll()["status"], "changed")
        self.assertEqual([r["revision"] for r in self.watch.list_receipts()], [1, 2])

    def test_symlink_hardlink_fifo_directory_and_insecure_modes_never_read(self):
        self.ready()
        outside = self.base / "unselected.txt"
        private_write(outside, b"do not read this")
        self.selected.unlink()
        for install, remove in [
            (lambda: self.selected.symlink_to(outside), self.selected.unlink),
            (lambda: os.link(outside, self.selected), self.selected.unlink),
            (lambda: os.mkfifo(self.selected, 0o600), self.selected.unlink),
            (self.selected.mkdir, self.selected.rmdir),
            (lambda: (private_write(self.selected), self.selected.chmod(0o644)), self.selected.unlink),
        ]:
            with self.subTest(install=install):
                install()
                with patch.object(file_watch.os, "read", side_effect=AssertionError("tried to read alias")):
                    self.assertEqual(self.watch.poll()["status"], "unavailable")
                remove()
        self.assertEqual(self.watch.list_receipts(), [])
        self.assertEqual(outside.read_bytes(), b"do not read this")

    def test_unknown_or_network_filesystem_is_rejected_before_snapshot_open(self):
        self.ready()
        for mount_type in ("nfs", "cifs", "fuse.sshfs", "unknown"):
            with self.subTest(mount_type=mount_type), patch.object(file_watch, "_mount_type",
                                                                return_value=mount_type):
                with patch.object(file_watch.sqlite3, "connect") as connect:
                    with self.assertRaisesRegex(WatchUnavailable, "local Linux filesystem"):
                        FileWatch(self.db)
                    connect.assert_not_called()
                with patch.object(file_watch.os, "read", side_effect=AssertionError("nonlocal read")):
                    self.assertEqual(self.watch.poll()["status"], "unavailable")

    def test_reject_cross_mount_alias_before_any_content_read(self):
        self.ready()
        original_mount = file_watch._mount
        def separate_mount(fd):
            marker = original_mount(fd)
            return marker + 1 if stat.S_ISREG(os.fstat(fd).st_mode) else marker
        with patch.object(file_watch, "_mount", side_effect=separate_mount):
            with patch.object(file_watch.os, "read", side_effect=AssertionError("mount alias read")):
                self.assertEqual(self.watch.poll()["status"], "unavailable")
        self.assertEqual(self.watch.list_receipts(), [])

    def test_oversize_malformed_utf8_and_binary_markers_never_make_receipts(self):
        self.ready()
        for payload in (b"x" * (MAX_BYTES + 1), b"\xffinvalid", b"begins\x00", "C1 \u0085".encode()):
            private_write(self.selected, payload)
            self.assertEqual(self.watch.poll()["status"], "unavailable")
            self.assertEqual(self.watch.poll()["status"], "unavailable")
        self.assertEqual(self.watch.list_receipts(), [])
        private_write(self.selected, b"x" * MAX_BYTES)
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.assertEqual(self.watch.poll()["status"], "changed")

    def test_inode_replacement_during_read_is_not_verified(self):
        self.ready()
        private_write(self.selected, b"read being replaced")
        candidate = self.watch.folder / "staged.txt"
        private_write(candidate, b"next coherent snapshot")
        raw_read = os.read
        replaced = False
        def replace_between_reads(fd, size):
            nonlocal replaced
            data = raw_read(fd, size)
            if not replaced:
                candidate.replace(self.selected)
                replaced = True
            return data
        with patch.object(file_watch.os, "read", side_effect=replace_between_reads):
            self.assertEqual(self.watch.poll()["status"], "unavailable")
        self.assertTrue(replaced)
        self.assertEqual(self.watch.poll()["status"], "confirming")
        self.assertEqual(self.watch.poll()["status"], "changed")
        self.assertEqual(len(self.watch.list_receipts()), 1)

    def test_replaced_watch_folder_does_not_silently_follow_new_root(self):
        rule = self.ready()
        self.watch.folder.rename(self.base / "old-watch-dir")
        self.watch.prepare_folder()
        private_write(self.selected, b"different destination after rename")
        with patch.object(file_watch.os, "read", side_effect=AssertionError("replacement folder read")):
            self.assertEqual(self.watch.poll()["status"], "unavailable")
        self.assertEqual(self.watch.list_receipts(), [])
        self.assertTrue(self.watch.stop(rule["rule_id"]))
        self.watch.arm(self.selected.name)
        self.assertEqual(self.watch.poll()["status"], "unchanged")

    def test_untrusted_workspace_or_watch_folder_is_not_repaired_or_followed(self):
        self.watch.folder.symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(WatchUnavailable):
            self.watch.prepare_folder()
        self.assertTrue(self.watch.folder.is_symlink())
        alias = self.base / "alias.sqlite"
        alias.symlink_to(self.db)
        with self.assertRaises(WatchUnavailable):
            FileWatch(alias)
        with self.assertRaises(WatchUnavailable):
            FileWatch(self.base / "missing.sqlite")
        self.assertFalse((self.base / "missing.sqlite").exists())
        self.base.chmod(0o755)
        try:
            with self.assertRaisesRegex(WatchUnavailable, "private"):
                FileWatch(self.db)
        finally:
            self.base.chmod(0o700)

    def test_concurrent_confirmers_cannot_duplicate_receipt(self):
        self.ready()
        private_write(self.selected, b"concurrently observed")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        barrier = threading.Barrier(2)
        outcomes = []
        with FileWatch(self.db) as second:
            def compete(watch):
                snapshot = watch._snapshot
                def concurrent(*args):
                    value = snapshot(*args)
                    barrier.wait(timeout=2)
                    return value
                try:
                    with patch.object(watch, "_snapshot", side_effect=concurrent):
                        outcomes.append(watch.poll()["status"])
                except BaseException as exc:
                    outcomes.append(exc)
            threads = [threading.Thread(target=compete, args=(w,)) for w in (self.watch, second)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3)
                self.assertFalse(t.is_alive())
        self.assertCountEqual(outcomes, ["superseded", "changed"])
        self.assertEqual(len(self.watch.list_receipts()), 1)

    def test_revoke_during_chunk_read_stops_the_following_read(self):
        rule = self.ready()
        private_write(self.selected, b"x" * 20000)
        raw_read, interruptions = os.read, []
        def revoke_on_read(fd, size):
            interruptions.append(size)
            self.assertTrue(self.watch.stop(rule["rule_id"]))
            return raw_read(fd, size)
        with patch.object(file_watch.os, "read", side_effect=revoke_on_read):
            self.assertEqual(self.watch.poll()["status"], "superseded")
        self.assertEqual(len(interruptions), 1)
        self.assertEqual(self.watch.list_receipts(), [])

    def test_revoke_returns_before_inflight_poll_and_it_cannot_publish_after_rearm(self):
        old = self.ready()
        private_write(self.selected, b"would complete")
        self.assertEqual(self.watch.poll()["status"], "confirming")
        observed, continue_poll = threading.Event(), threading.Event()
        results = []
        with FileWatch(self.db) as second:
            capture = second._snapshot
            def inflight(*args):
                data = capture(*args)
                observed.set()
                if not continue_poll.wait(2):
                    raise AssertionError("poll did not resume")
                return data
            def poller():
                try:
                    with patch.object(second, "_snapshot", side_effect=inflight):
                        results.append(second.poll())
                except BaseException as exc:
                    results.append(exc)
            t = threading.Thread(target=poller)
            t.start()
            try:
                self.assertTrue(observed.wait(2))
                self.assertTrue(self.watch.stop(old["rule_id"]))
                self.assertFalse(self.watch.stop(old["rule_id"]))
                self.assertEqual(self.watch.poll()["status"], "inactive")
                current = self.watch.arm(self.selected.name)
                self.assertNotEqual(current["rule_id"], old["rule_id"])
            finally:
                continue_poll.set()
                t.join(timeout=3)
                self.assertFalse(t.is_alive())
        self.assertEqual(results, [{"status": "superseded"}])
        self.assertEqual(self.watch.poll()["status"], "unchanged")
        self.assertEqual(self.watch.list_receipts(), [])


if __name__ == "__main__":
    unittest.main()
