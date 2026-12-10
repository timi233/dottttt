"""Standalone opt-in lease fence tests on a disposable SQLite turn store."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import unittest
from uuid import uuid4

from assistant_store import AssistantStore, TURN_LEASE, TURN_TTL


BASE = datetime(2027, 1, 9, 1, tzinfo=timezone.utc)
START = "合成测试原话"
REPLY = "合成当前答复"


class FencedTurnCompletionTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory(prefix="fenced-turn-fixture-"))
        self.path = Path(temporary) / "turns.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.path)))

    def ready(self, *, claim_at=BASE):
        thread = self.store.new_thread("合成测试会话")["id"]
        operation = str(uuid4())
        self.store.begin_turn(thread, operation, START, now=BASE)
        attempt = self.store.claim_turn(thread, operation, now=claim_at)["attempt_id"]
        self.assertIsNotNone(attempt)
        return thread, operation, attempt

    def test_fenced_exact_deadline_without_retry_cannot_publish(self):
        thread, op, attempt = self.ready()
        at = BASE + TURN_LEASE
        self.assertEqual(self.store.turn_status(thread, op, now=at)["state"], "unknown")
        fenced = self.store.complete_turn_fenced(thread, op, attempt, REPLY, now=at)
        self.assertEqual((fenced["state"], fenced["attempts"], fenced["lease_until"]),
                         ("unknown", 1, None))
        self.assertTrue(fenced["retryable"])
        self.assertIsNone(fenced["assistant_message"])
        self.assertEqual([(m["role"], m["text"]) for m in self.store.history(thread)],
                         [("user", START)])
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(reopened.turn_status(thread, op, now=at), fenced)
            self.assertIsNone(reopened.claim_turn(thread, op, now=at)["attempt_id"])
            with self.assertRaisesRegex(ValueError, "already closed"):
                reopened.complete_turn_fenced(thread, op, attempt, "另一条旧答复", now=at)
            self.assertEqual(reopened.history(thread), [fenced["user_message"]])

    def test_fenced_live_attempt_and_idempotent_persisted_answer(self):
        thread, op, attempt = self.ready()
        at = BASE + TURN_LEASE - timedelta(microseconds=1)
        answer = self.store.complete_turn_fenced(thread, op, attempt, REPLY, now=at)
        self.assertEqual(answer["state"], "complete")
        self.assertEqual(answer["assistant_message"]["text"], REPLY)
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(reopened.complete_turn_fenced(
                thread, op, attempt, "不能覆盖已完成答复", now=at + timedelta(seconds=2)), answer)
            self.assertEqual(reopened.history(thread),
                             [answer["user_message"], answer["assistant_message"]])

    def test_wrong_thread_and_other_attempt_do_not_publish_or_mutate(self):
        thread, op, attempt = self.ready()
        other, other_op, other_attempt = self.ready()
        self.assertNotEqual(attempt, other_attempt)
        before = (self.store.turn_status(thread, op, now=BASE),
                  self.store.turn_status(other, other_op, now=BASE))
        with self.assertRaisesRegex(ValueError, "unknown turn"):
            self.store.complete_turn_fenced(other, op, attempt, REPLY, now=BASE)
        with self.assertRaisesRegex(ValueError, "unknown or superseded"):
            self.store.complete_turn_fenced(thread, op, other_attempt, REPLY, now=BASE)
        self.assertEqual((self.store.turn_status(thread, op, now=BASE),
                          self.store.turn_status(other, other_op, now=BASE)), before)
        self.assertEqual(self.store.history(thread), [before[0]["user_message"]])
        self.assertEqual(self.store.history(other), [before[1]["user_message"]])

    def test_legacy_opt_out_and_operation_expiry_preempting_a_live_lease(self):
        legacy, legacy_op, legacy_attempt = self.ready()
        self.assertEqual(self.store.complete_turn(
            legacy, legacy_op, legacy_attempt, REPLY, now=BASE + TURN_LEASE)["state"], "complete")
        at = BASE + TURN_TTL
        thread, op, attempt = self.ready(claim_at=at - timedelta(seconds=1))
        expired = self.store.complete_turn_fenced(thread, op, attempt, REPLY, now=at)
        self.assertEqual(expired["state"], "unknown")
        self.assertFalse(expired["retryable"])
        self.assertIsNone(expired["assistant_message"])
        self.assertEqual(self.store.history(thread), [expired["user_message"]])

    def test_expired_worker_races_explicit_retry_across_reopen(self):
        thread, op, stale_attempt = self.ready()
        at = BASE + TURN_LEASE
        start = Barrier(2)
        results, errors = {}, []
        with closing(AssistantStore(self.path)) as reopened:
            def expired_worker():
                try:
                    start.wait(timeout=4)
                    results["stale"] = self.store.complete_turn_fenced(
                        thread, op, stale_attempt, "不得落盘的旧答复", now=at)["state"]
                except ValueError as exc:
                    if str(exc) == "unknown or superseded turn attempt":
                        results["stale"] = "superseded attempt"
                    else:
                        errors.append(exc)
                except Exception as exc:
                    errors.append(exc)

            def retry_worker():
                try:
                    start.wait(timeout=4)
                    results["retry"] = reopened.claim_turn(
                        thread, op, retry=True, expected_attempts=1, now=at)
                except Exception as exc:
                    errors.append(exc)

            workers = [Thread(target=run, daemon=True) for run in (expired_worker, retry_worker)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=8)
            self.assertFalse(any(worker.is_alive() for worker in workers))
            self.assertEqual(errors, [])
            self.assertIn(results["stale"], ("unknown", "superseded attempt"))
            claim = results["retry"]
            self.assertIsNotNone(claim["attempt_id"])
            self.assertNotEqual(claim["attempt_id"], stale_attempt)
            self.assertEqual(claim["turn"]["attempts"], 2)
            self.assertEqual(reopened.history(thread), [claim["turn"]["user_message"]])
            with self.assertRaisesRegex(ValueError, "unknown or superseded"):
                self.store.complete_turn_fenced(thread, op, stale_attempt, REPLY, now=at)
            done = reopened.complete_turn_fenced(thread, op, claim["attempt_id"], REPLY, now=at)
            self.assertEqual(done["state"], "complete")
            self.assertEqual(self.store.history(thread),
                             [done["user_message"], done["assistant_message"]])


if __name__ == "__main__":
    unittest.main()
