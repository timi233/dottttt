"""Portable checks for the dormant gate, not installed Windows evidence."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from windows import installed_fresh_workspace_acceptance as gate


class OrdinaryFreshAcceptanceContract(unittest.TestCase):
    def test_precreated_vendor_does_not_qualify_as_ordinary_first_launch(self):
        with TemporaryDirectory() as name:
            profile = Path(name)
            gate._require_fresh_start(profile)
            vendor = profile / "Dottttt"
            vendor.mkdir()
            with self.assertRaisesRegex(AssertionError, "genuinely empty"):
                gate._require_fresh_start(profile)
            self.assertEqual(list(profile.iterdir()), [vendor])

    def test_requires_same_volume_current_user_and_distinct_identity_for_all_three_entries(self):
        def row(index, private=True, volume=1):
            return gate._Facts((volume, index), (), private)

        profile, data, main, lease = (row(i) for i in range(4))
        gate._confirm_fresh_facts(profile, (data, main, lease))
        for facts in ((data, main), (data, main, row(3, private=False)), (data, main, main),
                      (data, main, row(3, volume=2)), (profile, main, lease)):
            with self.assertRaisesRegex(AssertionError, "did not create distinct"):
                gate._confirm_fresh_facts(profile, facts)

    def test_lease_reads_only_existing_synthetic_file_and_observes_owner_lifetime(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            path = root / "assistant.sqlite.service-lock"
            with self.assertRaises(sqlite3.OperationalError):
                gate._lease_busy(path)
            self.assertEqual(list(root.iterdir()), [])
            with closing(sqlite3.connect(path)) as owner:
                owner.execute("BEGIN IMMEDIATE")
                self.assertTrue(gate._lease_busy(path))
                owner.rollback()
                self.assertFalse(gate._lease_busy(path))
            self.assertEqual(list(root.iterdir()), [path])

    def test_legacy_constructor_retains_original_thread_without_network_or_worker(self):
        with TemporaryDirectory() as name, patch("socket.socket") as socket, patch("threading.Thread.start") as start:
            data = Path(name) / "Dottttt" / "data"
            identifier, history = gate._seed_legacy(data, "Old synthetic thread")
            self.assertTrue(identifier)
            self.assertEqual([(row["role"], row["text"]) for row in history],
                             [("user", "Synthetic original legacy message")])
            db, lease = data / "assistant.sqlite", data / "assistant.sqlite.service-lock"
            gate._require_closed_files(data, db, lease)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as reader:
                self.assertEqual(reader.execute("SELECT id,title FROM assistant_threads").fetchall(),
                                 [(identifier, "Old synthetic thread")])
            socket.assert_not_called()
            start.assert_not_called()

    def test_no_process_or_package_read_without_disposable_host(self):
        with patch.object(gate.sys, "platform", "linux"), \
             patch.object(gate.installed, "verify_phone_package") as read:
            with self.assertRaisesRegex(RuntimeError, "disposable Windows"):
                gate.run_fresh_workspace_acceptance(None, {})
            read.assert_not_called()
