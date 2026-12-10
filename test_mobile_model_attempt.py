"""Isolated SQLite evidence for exact mobile bound claim and completion."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, MAX_TURN_ATTEMPTS, TURN_LEASE, TURN_TTL


BASE = datetime(2027, 1, 11, 2, tzinfo=timezone.utc)
A, B = (sha256(b"synthetic scoped origin " + value).digest() for value in (b"A", b"B"))
TEXT = "合成手机请求"
REPLY = "合成模型答复"
DENIED = r"^mobile turn access denied$"


class MobileModelAttemptTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory(prefix="mobile-model-attempt-fixture-"))
        self.path = Path(temporary) / "assistant.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.path)))
        self.thread = self.store.new_thread("合成手机会话")["id"]
        self.other = self.store.new_thread("另一合成会话")["id"]
        self.op = str(uuid4())
        self.store.begin_mobile_model_turn(self.thread, self.op, TEXT, origin_binding=A, now=BASE)

    def claim(self, *, store=None, thread=None, operation=None, binding=A, expected=0, now=BASE):
        return (store or self.store).claim_mobile_model_turn(
            thread or self.thread, operation or self.op, origin_binding=binding,
            expected_attempts=expected, now=now)

    def ack(self, *, store=None, thread=None, operation=None, binding=A, now=BASE):
        return (store or self.store).mobile_model_turn_ack(
            thread or self.thread, operation or self.op, origin_binding=binding, now=now)

    def complete(self, attempt, *, store=None, thread=None, operation=None, binding=A,
                 reply=REPLY, now=BASE):
        return (store or self.store).complete_mobile_model_turn(
            thread or self.thread, operation or self.op, attempt, reply, origin_binding=binding, now=now)

    @staticmethod
    def state(name, attempts, retryable):
        return {"state": name, "attempts": attempts, "retryable": retryable}

    def test_pending_reopen_does_not_run_and_concurrent_initial_claim_has_one_owner(self):
        start, output, errors = Barrier(2), [], []
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.ack(store=reopened), self.state("pending", 0, True))

            def claim_in(store):
                try:
                    start.wait(timeout=4)
                    output.append(self.claim(store=store))
                except Exception as exc:
                    errors.append(exc)

            threads = [Thread(target=claim_in, args=(s,), daemon=True) for s in (self.store, reopened)]
            for worker in threads:
                worker.start()
            for worker in threads:
                worker.join(10)
            self.assertFalse(any(worker.is_alive() for worker in threads))
            self.assertEqual(errors, [])
            self.assertEqual(len(output), 2)
            self.assertEqual(sum(item["attempt_id"] is not None for item in output), 1)
            self.assertEqual([item["ack"] for item in output], [self.state("running", 1, False)] * 2)
            self.assertEqual(reopened.history(self.thread)[0]["text"], TEXT)
            self.assertEqual(len(reopened.history(self.thread)), 1)

    def test_wrong_origin_or_thread_cannot_claim_complete_view_or_supersede(self):
        attempt = self.claim()["attempt_id"]
        # Mark the operation logically superseded without updating its row.
        self.store.append(self.thread, "user", "后来收到的单机原话")
        self.assertEqual(self.ack(), self.state("superseded", 1, False))
        with closing(AssistantStore(self.path)) as reopened:
            for kwargs in ({"binding": B}, {"thread": self.other}, {"operation": str(uuid4())},
                           {"binding": A.hex()}, {"binding": bytearray(A)}):
                for action in (lambda: self.ack(store=reopened, **kwargs),
                               lambda: self.claim(store=reopened, expected=1, **kwargs),
                               lambda: self.complete(attempt, store=reopened, **kwargs)):
                    with self.assertRaisesRegex(ValueError, DENIED):
                        action()
            with reopened._tx():
                self.assertEqual(reopened._turn_row(self.thread, self.op)["state"], "running")
            self.assertEqual(len(reopened.history(self.thread)), 2)
            self.assertEqual(reopened.history(self.other), [])
            self.assertEqual(self.complete(attempt, store=reopened),
                             self.state("superseded", 1, False))
            self.assertEqual(len(reopened.history(self.thread)), 2)

    def test_ack_and_claim_never_read_raw_messages_and_only_mobile_attempt_can_complete(self):
        with patch.object(self.store, "_one", side_effect=AssertionError("raw record read")), \
             patch.object(self.store, "memory", side_effect=AssertionError("global memory read")):
            self.assertEqual(self.ack(), self.state("pending", 0, True))
            self.assertIsNone(self.claim(expected=1)["attempt_id"])
            attempt = self.claim()["attempt_id"]
            self.assertIsNotNone(attempt)
            self.assertIsNone(self.claim()["attempt_id"])

            for action in (self.store.complete_turn, self.store.complete_turn_fenced,
                           self.store.fail_turn):
                args = (self.thread, self.op, attempt)
                if action != self.store.fail_turn:
                    args += (REPLY,)
                with self.assertRaisesRegex(ValueError, "unknown or superseded"):
                    action(*args, now=BASE)
            self.assertEqual(self.complete(attempt), self.state("complete", 1, False))
            self.assertEqual(self.complete(attempt, reply="不能覆盖"),
                             self.state("complete", 1, False))
            self.assertEqual(self.ack(), self.state("complete", 1, False))
        self.assertEqual([(m["role"], m["text"]) for m in self.store.history(self.thread)],
                         [("user", TEXT), ("assistant", REPLY)])

    def test_expired_lease_after_restart_needs_fresh_exact_attempt_count(self):
        old = self.claim()["attempt_id"]
        at = BASE + TURN_LEASE
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.ack(store=reopened, now=at), self.state("unknown", 1, True))
            self.assertIsNone(self.claim(store=reopened, expected=0, now=at)["attempt_id"])
            self.assertEqual(self.complete(old, store=reopened, now=at),
                             self.state("unknown", 1, True))
            self.assertEqual(len(reopened.history(self.thread)), 1)
            current = self.claim(store=reopened, expected=1, now=at)["attempt_id"]
            self.assertIsNotNone(current)
            self.assertNotEqual(current, old)
            with self.assertRaisesRegex(ValueError, DENIED):
                self.complete(old, store=reopened, now=at + timedelta(seconds=1))
            self.assertEqual(self.complete(current, store=reopened, now=at + timedelta(seconds=1)),
                             self.state("complete", 2, False))
            self.assertEqual([(r["role"], r["text"]) for r in reopened.history(self.thread)],
                             [("user", TEXT), ("assistant", REPLY)])

    def test_noncanonical_attempt_values_rejected_and_budget_enforced(self):
        for invalid in (True, False, "0", None, -1, MAX_TURN_ATTEMPTS + 1):
            with self.assertRaisesRegex(ValueError, DENIED):
                self.claim(expected=invalid)
        self.assertEqual(self.ack(), self.state("pending", 0, True))
        for number in range(MAX_TURN_ATTEMPTS):
            claimed = self.claim(expected=number, now=BASE + number * TURN_LEASE)
            self.assertIsNotNone(claimed["attempt_id"])
        at = BASE + MAX_TURN_ATTEMPTS * TURN_LEASE
        self.assertEqual(self.ack(now=at), self.state("unknown", MAX_TURN_ATTEMPTS, False))
        self.assertIsNone(self.claim(expected=MAX_TURN_ATTEMPTS, now=at)["attempt_id"])
        self.assertEqual(len(self.store.history(self.thread)), 1)

    def test_operation_expiry_fences_an_otherwise_live_worker(self):
        at = BASE + TURN_TTL
        attempt = self.claim(now=at - timedelta(seconds=1))["attempt_id"]
        self.assertIsNotNone(attempt)
        self.assertEqual(self.complete(attempt, now=at), self.state("expired", 1, False))
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.ack(store=reopened, now=at), self.state("expired", 1, False))
            self.assertIsNone(self.claim(store=reopened, expected=1, now=at)["attempt_id"])
            self.assertEqual(len(reopened.history(self.thread)), 1)

    def test_desktop_turn_is_not_mobile_even_with_matching_text(self):
        desktop_op = str(uuid4())
        desktop = self.store.begin_turn(self.other, desktop_op, TEXT, now=BASE)
        attempt = self.store.claim_turn(self.other, desktop_op, now=BASE)["attempt_id"]
        self.assertTrue(desktop["created"])
        for action in (lambda: self.ack(thread=self.other, operation=desktop_op),
                       lambda: self.claim(thread=self.other, operation=desktop_op, expected=1),
                       lambda: self.complete(attempt, thread=self.other, operation=desktop_op)):
            with self.assertRaisesRegex(ValueError, DENIED):
                action()
        self.assertEqual(self.store.complete_turn_fenced(self.other, desktop_op, attempt,
                                                          REPLY, now=BASE)["state"], "complete")


if __name__ == "__main__":
    unittest.main()
