"""Synthetic regression for local receipt/attempt idempotency, not model execution."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier, Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, MAX_TURN_ATTEMPTS, TURN_LEASE, TURN_TTL, utc


BASE = datetime(2027, 1, 9, 1, tzinfo=timezone.utc)
TEXT = "合成对话，不访问模型"
REPLY = "本机合成回复"


class DurableTurns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "fixture.sqlite"
        self.s = AssistantStore(self.path)
        self.addCleanup(self.s.close)
        self.thread = self.s.new_thread("A")["id"]
        self.other = self.s.new_thread("B")["id"]
        self.op = str(uuid4())

    def begin(self, *, text=TEXT, now=BASE, op=None):
        return self.s.begin_turn(self.thread, op or self.op, text, now=now)

    def claim(self, *, now=BASE, retry=False, expected=None):
        return self.s.claim_turn(self.thread, self.op, retry=retry, expected_attempts=expected, now=now)

    def test_begin_is_durable_and_idempotent_and_payload_is_exact(self):
        initial = self.begin()
        self.assertTrue(initial["created"])
        view = initial["turn"]
        self.assertEqual((view["state"], view["attempts"], view["retryable"]), ("pending", 0, True))
        self.assertIsNone(view["assistant_message"])
        self.assertNotIn("attempt_id", view)
        self.assertEqual(view["expires_at"], utc(BASE + TURN_TTL))
        with closing(AssistantStore(self.path)) as restart:
            same = restart.begin_turn(self.thread, self.op, TEXT, now=BASE + timedelta(seconds=2))
            self.assertEqual(same, {"created": False, "turn": view})
            self.assertEqual(restart.history(self.thread), [view["user_message"]])
            self.assertEqual(restart.tracked_turns(self.thread, now=BASE), [view])

    def test_unknown_wrong_thread_wrong_payload_or_malformed_id_do_not_leak(self):
        original = self.begin()
        for thread, text in ((self.thread, TEXT + " "), (self.other, TEXT)):
            with self.subTest(thread=thread), self.assertRaisesRegex(ValueError, "ID cannot be reused"):
                self.s.begin_turn(thread, self.op, text, now=BASE)
        for invalid in (self.op.upper(), self.op.replace("-", ""), self.op[:12], 1, str(uuid4()).replace("-4", "-1")):
            with self.subTest(id=invalid), self.assertRaisesRegex(ValueError, "UUID v4"):
                self.s.begin_turn(self.thread, invalid, TEXT, now=BASE)
        for method in (self.s.turn_status, self.s.claim_turn):
            with self.assertRaisesRegex(ValueError, "unknown turn in this conversation"):
                method(self.other, self.op, now=BASE)
        self.assertEqual(self.s.history(self.other), [])
        self.assertEqual(self.s.tracked_turns(self.other, now=BASE), [])
        self.assertEqual(self.s.tracked_turns(self.thread, now=BASE), [original["turn"]])

    def test_replay_after_committed_reply_and_lost_receipt_keeps_one_reply(self):
        self.begin()
        a = self.claim()["attempt_id"]
        committed = self.s.complete_turn(self.thread, self.op, a, REPLY, now=BASE)
        self.assertEqual(committed["state"], "complete")
        self.assertFalse(committed["retryable"])
        with closing(AssistantStore(self.path)) as restarted:
            same = restarted.begin_turn(self.thread, self.op, TEXT, now=BASE)
            self.assertEqual(same, {"created": False, "turn": committed})
            same = restarted.complete_turn(self.thread, self.op, a, "should not replace", now=BASE)
            self.assertEqual(same, committed)
            self.assertIsNone(restarted.claim_turn(self.thread, self.op, retry=True,
                                                   expected_attempts=1, now=BASE)["attempt_id"])
            expected = [committed["user_message"], committed["assistant_message"]]
            self.assertEqual(restarted.history(self.thread), expected)
            self.assertEqual(restarted.tracked_turns(self.thread, now=BASE), [])

    def test_restart_before_first_claim_recovers_pending_for_explicit_retry(self):
        saved = self.begin()["turn"]
        with closing(AssistantStore(self.path)) as restarted:
            self.assertEqual(restarted.turn_status(self.thread, self.op, now=BASE), saved)
            self.assertEqual(restarted.history(self.thread), [saved["user_message"]])
            claimed = restarted.claim_turn(self.thread, self.op, retry=True, expected_attempts=0, now=BASE)
            self.assertEqual(claimed["turn"]["attempts"], 1)
            self.assertEqual(claimed["history"], [saved["user_message"]])
            self.assertIsNotNone(claimed["attempt_id"])

    def test_lease_exposes_uncertain_remote_result_then_manual_retry_one_receipt(self):
        saved = self.begin()["turn"]
        old = self.claim()
        with closing(AssistantStore(self.path)) as restarted:
            before = restarted.turn_status(self.thread, self.op, now=BASE + TURN_LEASE - timedelta(seconds=1))
            self.assertEqual((before["state"], before["retryable"]), ("running", False))
            at_lease = BASE + TURN_LEASE
            unknown = restarted.turn_status(self.thread, self.op, now=at_lease)
            self.assertEqual((unknown["state"], unknown["attempts"], unknown["retryable"]),
                             ("unknown", 1, True))
            self.assertIsNone(unknown["assistant_message"])
            self.assertEqual(restarted.history(self.thread), [saved["user_message"]])
            never_automatic = restarted.claim_turn(self.thread, self.op, now=at_lease)
            self.assertIsNone(never_automatic["attempt_id"])
            reopened = restarted.claim_turn(self.thread, self.op, retry=True, expected_attempts=1, now=at_lease)
            self.assertNotEqual(reopened["attempt_id"], old["attempt_id"])
            with self.assertRaisesRegex(ValueError, "superseded turn attempt"):
                self.s.complete_turn(self.thread, self.op, old["attempt_id"], "old model reply", now=at_lease)
            result = restarted.complete_turn(self.thread, self.op, reopened["attempt_id"], REPLY, now=at_lease)
            self.assertEqual(result["attempts"], 2)
            self.assertEqual(result["assistant_message"]["text"], REPLY)
            self.assertEqual(len(restarted.history(self.thread)), 2)

    def test_failed_unknown_and_replayed_retry_cannot_invoke_another_attempt(self):
        self.begin()
        first = self.claim()["attempt_id"]
        failed = self.s.fail_turn(self.thread, self.op, first, now=BASE)
        self.assertEqual((failed["state"], failed["attempts"], failed["retryable"]), ("failed", 1, True))
        self.assertIsNone(self.claim()["attempt_id"])
        with self.assertRaisesRegex(ValueError, "displayed attempt count"):
            self.claim(retry=True)
        second = self.claim(retry=True, expected=1)["attempt_id"]
        second_failure = self.s.fail_turn(self.thread, self.op, second, unknown=True, now=BASE)
        self.assertEqual((second_failure["state"], second_failure["attempts"]), ("unknown", 2))
        replay = self.claim(retry=True, expected=1)
        self.assertIsNone(replay["attempt_id"])
        self.assertEqual(replay["turn"], second_failure)
        self.assertEqual(len(self.s.history(self.thread)), 1)
        fresh = self.claim(retry=True, expected=2)
        self.assertEqual(fresh["turn"]["attempts"], MAX_TURN_ATTEMPTS)
        self.s.fail_turn(self.thread, self.op, fresh["attempt_id"], unknown=True, now=BASE)
        exhausted = self.claim(retry=True, expected=3)
        self.assertIsNone(exhausted["attempt_id"])
        self.assertEqual((exhausted["turn"]["state"], exhausted["turn"]["retryable"]), ("unknown", False))
        self.assertEqual(len(self.s.history(self.thread)), 1)

    def test_history_is_bounded_and_anchored_and_no_other_thread_entries(self):
        for i in range(30):
            self.s.append(self.thread, "user", f"fixture {i}")
            self.s.append(self.other, "user", f"other thread {i}")
        saved = self.begin()["turn"]
        # An independently appended assistant sentence with no later user is
        # not part of the original turn's context either.
        self.s.append(self.thread, "assistant", "added after the turn")
        first = self.claim()
        self.assertEqual(len(first["history"]), 24)
        self.assertEqual(first["history"][-1], saved["user_message"])
        self.assertTrue(all(row["thread_id"] == self.thread for row in first["history"]))
        self.assertFalse(any(row["text"] == "added after the turn" for row in first["history"]))
        self.s.fail_turn(self.thread, self.op, first["attempt_id"], now=BASE)
        second = self.claim(retry=True, expected=1)
        self.assertEqual(first["history"], second["history"])

    def test_newer_legacy_user_supersedes_cross_connection_and_prevents_late_reply(self):
        self.begin()
        first = self.claim()
        with closing(AssistantStore(self.path)) as restart:
            restart.append(self.thread, "user", "newer legacy user request")
            self.assertEqual(restart.turn_status(self.thread, self.op, now=BASE)["state"], "superseded")
            late = self.s.complete_turn(self.thread, self.op, first["attempt_id"], REPLY, now=BASE)
            self.assertEqual(late["state"], "superseded")
            self.assertIsNone(late["assistant_message"])
            self.assertEqual([m["role"] for m in restart.history(self.thread)], ["user", "user"])
            self.assertIsNone(restart.claim_turn(self.thread, self.op, retry=True,
                                                expected_attempts=1, now=BASE)["attempt_id"])

    def test_newer_tracked_turn_supersedes_older_but_not_completed_reply(self):
        self.begin()
        older = self.claim()
        new_op = str(uuid4())
        self.begin(op=new_op, text="new tracked request")
        self.assertEqual(self.s.turn_status(self.thread, self.op, now=BASE)["state"], "superseded")
        self.assertEqual(self.s.fail_turn(self.thread, self.op, older["attempt_id"],
                                          unknown=True, now=BASE)["state"], "superseded")
        fresh = self.s.claim_turn(self.thread, new_op, now=BASE)
        done = self.s.complete_turn(self.thread, new_op, fresh["attempt_id"], REPLY, now=BASE)
        self.begin(op=str(uuid4()), text="even newer")
        self.assertEqual(self.s.turn_status(self.thread, new_op, now=BASE), done)

    def test_listing_is_bounded_and_expiry_prevents_restart_retry(self):
        self.begin()
        for i in range(40):
            self.begin(op=str(uuid4()), text=f"synthetic {i}")
        next_ops = self.s.tracked_turns(self.thread, now=BASE)
        self.assertEqual(len(next_ops), 25)
        self.assertEqual(next_ops[0]["state"], "pending")
        self.assertTrue(all(item["state"] == "superseded" for item in next_ops[1:]))
        last = next_ops[0]["id"]
        expired = self.s.turn_status(self.thread, last, now=BASE + TURN_TTL)
        self.assertEqual((expired["state"], expired["retryable"]), ("expired", False))
        self.assertIsNone(self.s.claim_turn(self.thread, last, retry=True, expected_attempts=0,
                                           now=BASE + TURN_TTL)["attempt_id"])
        self.assertEqual(self.s.tracked_turns(self.thread, now=BASE + TURN_TTL), [])

    def test_concurrent_same_operation_accepts_user_message_and_claim_at_most_once(self):
        gate = Barrier(2)
        accepted, claims, errors = [], [], []
        with closing(AssistantStore(self.path)) as second:
            def worker(store):
                try:
                    gate.wait(timeout=3)
                    accepted.append(store.begin_turn(self.thread, self.op, TEXT, now=BASE))
                    gate.wait(timeout=3)
                    claims.append(store.claim_turn(self.thread, self.op,
                                                   retry=True, expected_attempts=0, now=BASE))
                except BaseException as exc:
                    errors.append(exc)
            workers = [Thread(target=worker, args=(store,)) for store in (self.s, second)]
            for w in workers:
                w.start()
            for w in workers:
                w.join(timeout=5)
                self.assertFalse(w.is_alive())
        self.assertEqual(errors, [])
        self.assertCountEqual([a["created"] for a in accepted], [True, False])
        self.assertEqual(sum(c["attempt_id"] is not None for c in claims), 1)
        self.assertEqual(len(self.s.history(self.thread)), 1)

    def test_atomic_rollback_on_interrupted_user_or_reply_write(self):
        actual_insert = self.s._insert
        def interrupted_turn(table, **fields):
            if table == "turn_operations":
                raise sqlite3.OperationalError("synthetic interruption")
            return actual_insert(table, **fields)
        with patch.object(self.s, "_insert", side_effect=interrupted_turn):
            with self.assertRaises(sqlite3.OperationalError):
                self.begin()
        self.assertEqual(self.s.history(self.thread), [])
        self.begin()
        a = self.claim()["attempt_id"]
        def interrupted_reply(table, **fields):
            row = actual_insert(table, **fields)
            if fields.get("role") == "assistant":
                raise sqlite3.OperationalError("synthetic interruption after insert")
            return row
        with patch.object(self.s, "_insert", side_effect=interrupted_reply):
            with self.assertRaises(sqlite3.OperationalError):
                self.s.complete_turn(self.thread, self.op, a, REPLY, now=BASE)
        self.assertEqual(len(self.s.history(self.thread)), 1)
        self.assertEqual(self.s.turn_status(self.thread, self.op, now=BASE)["state"], "running")
        self.assertEqual(self.s.complete_turn(self.thread, self.op, a, REPLY, now=BASE)["state"], "complete")
        self.assertEqual(len(self.s.history(self.thread)), 2)


if __name__ == "__main__":
    unittest.main()
