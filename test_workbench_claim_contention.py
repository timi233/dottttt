"""Real database lock coverage for the background, pre-execution queue claim."""
import base64
from contextlib import closing
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from server import Workbench


class ObservedWorkbench(Workbench):
    def __init__(self, path):
        self.allow_claim = Event()
        self.attempts = Queue()
        self.executions = []
        self.settled = Event()
        super().__init__(path)

    def _claim(self):
        # Set up the queued item and contention before admitting the first claim.
        if not self.allow_claim.is_set():
            return None
        try:
            claimed = super()._claim()
        except sqlite3.Error as exc:
            self.attempts.put(exc)
            raise
        self.attempts.put(claimed)
        return claimed

    def _process(self, key, scope):
        self.executions.append(key)
        return super()._process(key, scope)

    def _settle_terminal(self, *args):
        saved = super()._settle_terminal(*args)
        self.settled.set()
        return saved


class WorkbenchClaimContention(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "claim.sqlite"
        self.wb = self.enterContext(closing(ObservedWorkbench(self.path)))
        self.blocker = self.enterContext(closing(sqlite3.connect(self.path, isolation_level=None)))
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.addCleanup(self.model.assert_not_called)
        self.assertEqual(self.blocker.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        with self.wb.lock:
            self.wb.db.execute("PRAGMA busy_timeout=75")

    def check_blocked_claim(self, lock):
        wb, other = self.wb, self.blocker
        key = wb.new({"expected": 1, "instruction": "synthetic attachment"})["batch_id"]
        self.assertEqual(wb.upload(key, {"filename": "sample.txt", "event_id": "one",
                                        "data": base64.b64encode(b"test evidence").decode()})["state"], "queued")
        other.execute("BEGIN " + lock)
        try:
            wb.allow_claim.set()
            wb.wake.set()
            self.assertIsNone(wb.attempts.get(timeout=5))
            self.assertTrue(wb.worker.is_alive())
            self.assertEqual(wb.executions, [])
            self.assertEqual(other.execute("SELECT outcome,result FROM workbench_tasks WHERE id=?", (key,)).fetchone(),
                             (None, None))
            with wb.lock:
                self.assertEqual(wb.db.execute("PRAGMA busy_timeout").fetchone()[0], 75)
        finally:
            other.rollback()
        # Do not notify the worker, resend an HTTP request or recreate the job.
        self.assertTrue(wb.settled.wait(7))
        self.assertEqual(wb.status(key)["state"], "complete")
        self.assertEqual(wb.executions, [key])
        self.assertEqual(other.execute("SELECT outcome FROM assistant_task_alerts WHERE task_id=?", (key,)).fetchall(),
                         [("complete",)])
        self.assertTrue(wb.worker.is_alive())

    def test_exclusive_lock_blocks_select(self):
        self.check_blocked_claim("EXCLUSIVE")

    def test_reserved_writer_blocks_claim_update(self):
        self.check_blocked_claim("IMMEDIATE")

    def test_non_lock_sql_error_remains_visible(self):
        self.blocker.execute("DROP TABLE workbench_feishu_jobs")
        with self.assertRaises(sqlite3.OperationalError) as err:
            Workbench._claim(self.wb)
        self.assertEqual(err.exception.sqlite_errorcode, sqlite3.SQLITE_ERROR)
        self.assertEqual(self.wb.db.execute("PRAGMA busy_timeout").fetchone()[0], 75)
