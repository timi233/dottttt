"""Synthetic owner filesystem proof; no live app, model, or network."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.desktop.unix_exact_profile_fixture import ProfileUnavailable, open_selected_profile


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX descriptor proof")
class ExactUnixProfileTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="dot-unix-profile-"))).resolve()
        self.a = self.home / "alpha.sqlite"
        self.b = self.home / "bravo.sqlite"

    def create(self, path, marker=None):
        # Match the selected app's private mode, without writing any live DB.
        previous = os.umask(0o077)
        try:
            store = AssistantStore(str(path))
            try:
                if marker is not None:
                    identifier = store.new_thread("Synthetic retained history")["id"]
                    store.append(identifier, "assistant", marker)
            finally:
                store.close()
        finally:
            os.umask(previous)

    def test_fresh_db_missing_then_initialized_by_actual_app_store(self):
        with self.assertRaisesRegex(ProfileUnavailable, "not initialized"), open_selected_profile(self.a):
            self.fail("no initial proof for a nonexistent DB")
        self.assertEqual(list(self.home.iterdir()), [])
        self.a.touch(mode=0o600)  # An empty file is not a SQLite profile yet.
        with self.assertRaisesRegex(ProfileUnavailable, "not a stable initialized SQLite"), open_selected_profile(self.a):
            self.fail("empty file was admitted")
        self.assertEqual(self.a.stat().st_size, 0)
        self.create(self.a)
        old = self.a.read_bytes()
        with open_selected_profile(self.a) as bound:
            self.assertTrue(bound.confirm(bound.review(), confirmed=True))
        self.assertEqual(self.a.read_bytes(), old)

    def test_distinct_named_dbs_in_same_dir_cannot_share_review_even_when_contents_match(self):
        self.create(self.a)
        self.b.write_bytes(self.a.read_bytes())
        self.b.chmod(0o600)
        with open_selected_profile(self.a) as first, open_selected_profile(self.b) as second:
            ticket = first.review()
            other_ticket = second.review()
            self.assertFalse(second.confirm(ticket, confirmed=True))
            self.assertFalse(first.confirm(other_ticket, confirmed=True))
            self.assertTrue(second.confirm(other_ticket, confirmed=True))
            self.assertTrue(first.confirm(ticket, confirmed=True))
            self.assertFalse(first.confirm(ticket, confirmed=True))

    def test_atomic_replacement_rejects_old_receipt_and_preserves_backup(self):
        self.create(self.a, marker="saved synthetic reply")
        backup = self.home / "history.sqlite"
        prior = hashlib.sha256(self.a.read_bytes()).digest()
        with open_selected_profile(self.a) as first:
            ticket = first.review()
            self.a.rename(backup)
            self.create(self.a)
            # Compare a liveness check after replacement without reading even
            # SQLite magic from the new file until it is selected explicitly.
            with patch("os.pread", side_effect=AssertionError("changed profile must not be read")):
                self.assertFalse(first.confirm(ticket, confirmed=True))
                with self.assertRaises(ProfileUnavailable):
                    first.review()
            self.assertEqual(hashlib.sha256(backup.read_bytes()).digest(), prior)
            with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as saved:
                self.assertEqual(saved.execute("SELECT role, text FROM assistant_messages").fetchall(),
                                 [("assistant", "saved synthetic reply")])
            with open_selected_profile(self.a) as fresh:
                self.assertFalse(fresh.confirm(ticket, confirmed=True))
                self.assertTrue(fresh.confirm(fresh.review(), confirmed=True))
            # Move the original back. A binding observed stale stays stale.
            self.a.rename(self.b)
            backup.rename(self.a)
            self.assertEqual(hashlib.sha256(self.a.read_bytes()).digest(), prior)
            with self.assertRaises(ProfileUnavailable):
                first.review()

    def test_path_traversal_linked_parents_leaf_hardlink_and_public_dir_all_denied(self):
        self.create(self.a)
        linked_parent = self.home / "folder-alias"
        real_parent = self.home / "nested"
        real_parent.mkdir(mode=0o700)
        self.create(real_parent / "data.sqlite")
        linked_parent.symlink_to(real_parent, target_is_directory=True)
        leaf_link = self.b
        leaf_link.symlink_to(self.a)
        sources = (
            "alpha.sqlite", str(self.home) + "/./alpha.sqlite", str(self.home) + "/../alpha.sqlite",
            str(self.home) + "//alpha.sqlite", str(self.home) + "/\x00file", linked_parent / "data.sqlite",
            leaf_link, "///" + str(self.a),
        )
        with patch("os.pread", side_effect=AssertionError("invalid path must not be read")):
            for source in sources:
                with self.subTest(case=source):
                    with self.assertRaises(ProfileUnavailable), open_selected_profile(source):
                        self.fail("unexpected valid profile")
            leaf_link.unlink()
            os.link(self.a, self.b)
            with self.assertRaises(ProfileUnavailable), open_selected_profile(self.a):
                self.fail("hard link with owned inode admitted")
            self.b.unlink()
            self.home.chmod(0o755)
            try:
                with self.assertRaises(ProfileUnavailable), open_selected_profile(self.a):
                    self.fail("nonprivate owner directory admitted")
            finally:
                self.home.chmod(0o700)

    def test_in_place_change_invalidates_current_review_not_future_explicit_review(self):
        self.create(self.a)
        with open_selected_profile(self.a) as bound:
            prior = self.a.stat()
            receipt = bound.review()
            os.utime(self.a, ns=(prior.st_atime_ns, prior.st_mtime_ns + 2_000_000_000))
            self.assertEqual(self.a.stat().st_ino, prior.st_ino)
            self.assertFalse(bound.confirm(receipt, confirmed=True))
            self.assertTrue(bound.confirm(bound.review(), confirmed=True))

    def test_decline_superseding_and_close_require_new_review(self):
        self.create(self.a)
        with open_selected_profile(self.a) as bound:
            first = bound.review()
            current = bound.review()
            self.assertFalse(bound.confirm(first, confirmed=True))
            self.assertFalse(bound.confirm(current, confirmed=False))
            self.assertFalse(bound.confirm(current, confirmed=True))
            last = bound.review()
        self.assertFalse(bound.confirm(last, confirmed=True))
        with self.assertRaises(ProfileUnavailable):
            bound.review()

    def test_symlink_swap_after_review_fails_without_reading_target(self):
        self.create(self.a)
        self.create(self.b)
        with open_selected_profile(self.a) as bound:
            ticket = bound.review()
            old = self.home / "old.sqlite"
            self.a.rename(old)
            self.a.symlink_to(self.b)
            with patch("os.pread", side_effect=AssertionError("must not follow swap")):
                self.assertFalse(bound.confirm(ticket, confirmed=True))
                with self.assertRaises(ProfileUnavailable):
                    bound.review()

    def test_foreign_thread_cannot_consume_creating_owners_review(self):
        self.create(self.a)
        with open_selected_profile(self.a) as bound:
            receipt = bound.review()
            result = []
            worker = Thread(target=lambda: result.append(bound.confirm(receipt, confirmed=True)))
            worker.start()
            worker.join(timeout=2)
            self.assertEqual(result, [False])
            self.assertTrue(bound.confirm(receipt, confirmed=True))

    def test_caller_oserror_is_not_rebranded_as_profile_validation(self):
        self.create(self.a)
        marker = OSError("synthetic caller issue")
        with self.assertRaises(OSError) as failure:
            with open_selected_profile(self.a):
                raise marker
        self.assertIs(failure.exception, marker)


if __name__ == "__main__":
    unittest.main()
