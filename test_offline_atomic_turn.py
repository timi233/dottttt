"""The fixed offline receipt commits with its user message, never a provider answer."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, OFFLINE, ROOT
from assistant_store import AssistantStore


class AtomicOfflineTurn(unittest.TestCase):
    def setUp(self):
        base = self.enterContext(TemporaryDirectory())
        self.db = Path(base) / "synthetic.sqlite"
        self.s = self.connect()
        self.t = self.s.new_thread("receipt")["id"]
        self.path = ROOT + "/threads/" + self.t + "/turns"
        self.api = AssistantAPI(self.s)
        self.operation = str(uuid4())
        self.body = {"id": self.operation, "text": "离线合成消息"}

    def connect(self):
        return self.enterContext(closing(AssistantStore(self.db)))

    def test_fresh_modern_post_is_one_durable_write_without_reading_model_context(self):
        writes = []
        self.s._db.set_trace_callback(lambda sql: writes.append(1) if sql == "BEGIN IMMEDIATE" else None)
        try:
            with patch.object(self.s, "memory", side_effect=AssertionError("memory read")), \
                    patch.object(self.api, "_answer", side_effect=AssertionError("provider used")):
                doc = self.api.handle("POST", self.path, self.body)
        finally:
            self.s._db.set_trace_callback(None)
        self.assertEqual(len(writes), 1, "persist current text and its fixed offline receipt together")
        turn = doc["turn"]
        self.assertEqual((turn["state"], turn["attempts"], turn["retryable"]), ("complete", 1, False))
        self.assertEqual(doc["messages"], [turn["user_message"], turn["assistant_message"]])
        self.assertEqual([m["text"] for m in doc["messages"]], [self.body["text"], OFFLINE])
        reopened = self.connect()
        self.assertEqual(AssistantAPI(reopened).handle("POST", self.path, self.body), doc)
        other = reopened.new_thread("different")["id"]
        for badpath, body in ((self.path, dict(self.body, text="different")),
                              (ROOT + "/threads/" + other + "/turns", self.body)):
            with self.assertRaises(ValueError):
                AssistantAPI(reopened).handle("POST", badpath, body)
        self.assertEqual(reopened.history(self.t), doc["messages"])

    def test_rollback_of_receipt_leaves_no_message_or_operation_and_restores_older_pending(self):
        old = str(uuid4())
        self.s.begin_turn(self.t, old, "older")
        before = self.s.history(self.t)
        self.s._db.execute("""CREATE TEMP TRIGGER fixture_fail_receipt BEFORE INSERT ON assistant_messages
          WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'fixture stopped receipt'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.api.handle("POST", self.path, self.body)
        reopened = self.connect()
        self.assertEqual(reopened.history(self.t), before)
        self.assertEqual(reopened.turn_status(self.t, old)["state"], "pending")
        with self.assertRaises(ValueError):
            reopened.turn_status(self.t, self.operation)
        completed = AssistantAPI(reopened).handle("POST", self.path, self.body)["turn"]
        self.assertEqual(completed["state"], "complete")
        self.assertEqual(reopened.turn_status(self.t, old)["state"], "superseded")

    def test_concurrent_duplicate_connections_commit_one_exact_pair(self):
        apis = [AssistantAPI(self.connect()) for _ in range(2)]
        barrier = Barrier(2)
        def submit(api):
            barrier.wait(timeout=3)
            return api.handle("POST", self.path, self.body)
        with ThreadPoolExecutor(2) as pool:
            left, right = pool.map(submit, apis)
        self.assertEqual(left, right)
        self.assertEqual([m["text"] for m in self.s.history(self.t)], [self.body["text"], OFFLINE])
        self.assertEqual(len({left["turn"]["assistant_message"]["id"], right["turn"]["assistant_message"]["id"]}), 1)

    def test_duplicate_incomplete_operations_stay_read_only_and_private_origins_stay_denied(self):
        for state in ("pending", "running", "failed", "unknown", "mobile", "native", "legacy"):
            with self.subTest(state=state):
                op, text = str(uuid4()), "synthetic " + state
                if state == "mobile":
                    self.s.begin_mobile_model_turn(self.t, op, text, origin_binding=b"m"*32)
                elif state == "native":
                    self.s.begin_native_model_turn(self.t, op, text, origin_binding=b"n"*32)
                elif state == "legacy":
                    op = "ld-" + op
                    self.s.begin_turn(self.t, op, text, _legacy_desktop=True)
                else:
                    self.s.begin_turn(self.t, op, text)
                    if state != "pending":
                        claim = self.s.claim_turn(self.t, op)
                        if state != "running":
                            self.s.fail_turn(self.t, op, claim["attempt_id"], unknown=state == "unknown")
                before = self.s.history(self.t)
                if state in ("mobile", "native", "legacy"):
                    with self.assertRaises(ValueError):
                        self.api.handle("POST", self.path, {"id": op, "text": text})
                else:
                    expect = self.s.turn_status(self.t, op)
                    self.assertEqual(expect["state"], state)
                    self.assertEqual(self.api.handle("POST", self.path, {"id": op, "text": text})["turn"], expect)
                self.assertEqual(self.s.history(self.t), before)
