"""Admission must not leave work that the Workbench cannot show or own."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from server import Problem, Workbench


class AtomicTaskCreation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "work.db"
        self.work = Workbench(path, "synthetic-never-started", _defer_worker=True)
        self.addCleanup(self.work.close)
        # A separate connection sees only committed changes. Never start a worker.
        self.reader = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(self.reader.close)

    def counts(self):
        return self.reader.execute("""SELECT
            (SELECT count(*) FROM batches), (SELECT count(*) FROM outbox),
            (SELECT count(*) FROM workbench_tasks)""").fetchone()

    def check_index_failure(self, expected):
        prior = self.work.new({"instruction": "keep this one", "expected": 2})["batch_id"]
        self.work.wake.clear()
        snapshot = self.counts()
        self.work.db.execute("""CREATE TEMP TRIGGER fail_index BEFORE INSERT ON workbench_tasks
            BEGIN SELECT RAISE(ABORT,'fixture index failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture index failure"):
            self.work.new({"instruction": "试着整理", "expected": expected})
        self.assertEqual(self.counts(), snapshot)
        self.assertFalse(self.work.db.in_transaction)
        self.assertFalse(self.work.wake.is_set())
        self.assertEqual(self.work.status(prior)["instruction"], "keep this one")
        self.work.db.execute("DROP TRIGGER fail_index")
        # Recovery on the very same connection; no implicit retry or duplicate.
        result = self.work.new({"instruction": "试着整理", "expected": expected})
        self.assertEqual(self.counts(), (2, int(expected == 0), 2))
        self.assertEqual(self.work.wake.is_set(), expected == 0)
        self.assertEqual(result["expected"], expected)
        self.assertEqual(result["state"], "queued" if expected == 0 else "collecting")
        self.assertEqual(result["ready"], 0)
        self.assertEqual(result["files"], [])
        (thread,) = self.reader.execute("SELECT thread FROM workbench_tasks WHERE id=?",
                                        (result["batch_id"],)).fetchone()
        self.assertEqual(self.work.core.status(self.work.scope(thread), result["batch_id"])["instruction"],
                         "试着整理")
        if expected == 0:
            (payload,) = self.reader.execute("SELECT payload FROM outbox WHERE batch_id=?",
                                            (result["batch_id"],)).fetchone()
            self.assertEqual(json.loads(payload), {"batch_id": result["batch_id"],
                                                   "instruction": "试着整理", "files": []})

    def test_collecting_index_failure_rolls_back(self):
        self.check_index_failure(2)

    def test_open_count_index_failure_rolls_back(self):
        self.check_index_failure(None)

    def test_text_index_failure_rolls_back_outbox_too(self):
        self.check_index_failure(0)

    def test_text_not_visible_before_its_index(self):
        # Observe during a successful creation, not just after a rollback.
        observed = []
        def observe():
            observed.append(self.counts())
            return 0
        self.work.db.create_function("fixture_observe", 0, observe)
        self.work.db.execute("""CREATE TEMP TRIGGER observe_index BEFORE INSERT ON workbench_tasks
            BEGIN SELECT fixture_observe(); END""")
        self.work.new({"instruction": "some text", "expected": 0})
        self.assertEqual((observed, self.counts()), ([(0, 0, 0)], (1, 1, 1)))

    def test_invalid_requests_do_not_create_work(self):
        for expected, instruction in ((0, ""), (None, "  "), (True, "x"), (-1, "x")):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                self.work.new({"instruction": instruction, "expected": expected})
        self.work.model = None
        with self.assertRaises(Problem):
            self.work.new({"instruction": "text", "expected": 0})
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertFalse(self.work.db.in_transaction)
        self.assertFalse(self.work.wake.is_set())
