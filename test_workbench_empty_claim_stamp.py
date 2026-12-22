"""Empty queue polling is cheap without concealing visible work or busy storage."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from inbox import Inbox
from server import Workbench


class EmptyClaimStampTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "work.sqlite"
        self.work = self.enterContext(closing(Workbench(self.db, model="synthetic-unused", _defer_worker=True)))
        self.peer = self.enterContext(closing(sqlite3.connect(self.db, isolation_level=None, timeout=0)))
        self.scans = []
        self.work.db.set_trace_callback(lambda sql: self.scans.append(1) if sql.startswith("SELECT w.id,w.thread,") else None)

    def enqueue_peer(self, count=1):
        keys = []
        self.peer.execute("BEGIN IMMEDIATE")
        try:
            for _ in range(count):
                thread = uuid4().hex
                key = Inbox._begin_text(self.peer, Inbox._prepare_text(self.work.scope(thread), "Synthetic queued text"))
                self.peer.execute("INSERT INTO workbench_tasks(id,thread) VALUES(?,?)", (key, thread))
                keys.append(key)
            self.peer.commit()
        except BaseException:
            self.peer.rollback()
            raise
        return keys

    def test_full_scan_skipped_only_between_unchanged_empty_snapshots(self):
        self.assertIsNone(self.work._claim())
        self.assertIsNone(self.work._claim())
        self.assertEqual(len(self.scans), 1)
        local_id = self.work.new({"expected": 0, "instruction": "Synthetic local"})["batch_id"]
        self.assertEqual(self.work._claim()[0], local_id)
        self.assertIsNone(self.work._claim())
        self.assertIsNone(self.work._claim())
        self.assertEqual(len(self.scans), 3)
        peer_ids = self.enqueue_peer(2)
        self.assertEqual([self.work._claim()[0], self.work._claim()[0]], peer_ids)
        self.assertIsNone(self.work._claim())
        self.assertEqual(len(self.scans), 6)

    def test_busy_version_read_does_not_cache_missing_or_unknown_work(self):
        self.assertIsNone(self.work._claim())
        key, = self.enqueue_peer()
        self.peer.execute("BEGIN EXCLUSIVE")
        try:
            self.assertIsNone(self.work._claim())  # actual SQLITE_BUSY; no reset or wait
            self.assertEqual(len(self.scans), 1)
        finally:
            self.peer.rollback()
        self.assertEqual(self.work._claim()[0], key)
        self.assertIsNone(self.work._claim())

    def test_rollback_and_collecting_to_queued_on_another_connection(self):
        task = self.work.new({"expected": None, "instruction": "Synthetic partial"})
        key = task["batch_id"]
        self.assertIsNone(self.work._claim())
        self.peer.execute("BEGIN IMMEDIATE")
        self.peer.execute("UPDATE batches SET state='queued' WHERE id=?", (key,))
        self.peer.rollback()
        self.assertIsNone(self.work._claim())
        self.work.upload(key, {"event_id": "one", "filename": "sample.txt", "data": "eA=="})
        self.assertIsNone(self.work._claim())
        self.work.start(key)
        self.assertEqual(self.work._claim()[0], key)
        self.assertIsNone(self.work._claim())

    def test_repeated_idle_poll_does_not_scale_with_finished_history(self):
        self.peer.execute("BEGIN IMMEDIATE")
        self.peer.executemany("INSERT INTO batches(id,scope,instruction,expected,state) "
                              "VALUES(?,?,'synthetic completed',0,'queued')",
                              ((str(i), "synthetic"+str(i)) for i in range(8000)))
        self.peer.executemany("INSERT INTO workbench_tasks(id,thread,outcome) VALUES(?,?,'complete')",
                              ((str(i), "synthetic"+str(i)) for i in range(8000)))
        self.peer.commit()
        calls = []
        self.work.db.set_progress_handler(lambda: calls.append(1) or 0, 25)
        try:
            self.assertIsNone(self.work._claim())
            initial = len(calls)
            calls.clear()
            self.assertIsNone(self.work._claim())
            unchanged = len(calls)
        finally:
            self.work.db.set_progress_handler(None, 0)
        self.assertGreater(initial, 300)
        self.assertLess(unchanged, 3)
