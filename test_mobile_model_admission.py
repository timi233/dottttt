"""Real temporary SQLite tests for unmounted mobile model admission."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, TURN_TTL


BASE = datetime(2027, 1, 11, 1, tzinfo=timezone.utc)
TEXT = "仅合成的手机续聊原话"
A = sha256(b"synthetic workspace/device/session/consent A").digest()
B = sha256(b"synthetic workspace/device/session/consent B").digest()


class MobileAdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory(prefix="mobile-admission-fixture-"))
        self.path = Path(temp) / "assistant.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.path)))
        self.thread = self.store.new_thread("合成会话")["id"]
        self.other = self.store.new_thread("另一合成会话")["id"]
        self.op = str(uuid4())

    def admit(self, *, store=None, op=None, thread=None, text=TEXT, binding=A, now=BASE):
        return (store or self.store).begin_mobile_model_turn(
            thread or self.thread, op or self.op, text, origin_binding=binding, now=now)

    @staticmethod
    def binding_rows(store):
        with store._tx():
            return [tuple(row) for row in store._db.execute(
                "SELECT operation_id,origin_binding FROM assistant_mobile_turn_origins")]

    def test_pending_and_exact_origin_persist_without_claim_or_raw_receipt(self):
        self.store.save_memory("synthetic global preference not part of admission")
        with patch.object(self.store, "memory", side_effect=AssertionError("global read")):
            self.assertEqual(self.admit(), {"created": True, "state": "pending"})
        self.assertEqual(self.binding_rows(self.store), [(self.op, A)])
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.admit(store=reopened), {"created": False, "state": "pending"})
            self.assertEqual(self.binding_rows(reopened), [(self.op, A)])
            status = reopened.turn_status(self.thread, self.op, now=BASE)
            self.assertEqual((status["attempts"], status["lease_until"], status["assistant_message"]),
                             (0, None, None))
            self.assertFalse(status["retryable"])
            self.assertEqual([(r["role"], r["text"]) for r in reopened.history(self.thread)],
                             [("user", TEXT)])
            self.assertEqual(reopened.history(self.other), [])

    def test_wrong_scope_binding_body_and_bad_input_are_uniform_denials(self):
        self.admit()
        case_calls = (
            {"thread": self.other}, {"thread": "f" * 32}, {"binding": B},
            {"binding": A.hex()}, {"binding": A[:-1]}, {"binding": bytearray(A)},
            {"op": "not a UUID"}, {"text": TEXT + " "}, {"text": ""}, {"text": "x" * 8001},
            {"op": str(uuid4()), "thread": "f" * 32},
        )
        with closing(AssistantStore(self.path)) as reopened:
            for kwargs in case_calls:
                with self.subTest(fields=tuple(kwargs)):
                    with self.assertRaisesRegex(ValueError, r"^mobile turn admission denied$"):
                        self.admit(store=reopened, **kwargs)
            self.assertEqual(self.binding_rows(reopened), [(self.op, A)])
            self.assertEqual(reopened.history(self.other), [])
            self.assertEqual(len(reopened.history(self.thread)), 1)

    def test_desktop_collision_cannot_rebind_and_legacy_cannot_execute_mobile(self):
        self.store.begin_turn(self.other, self.op, TEXT, now=BASE)
        with self.assertRaisesRegex(ValueError, r"^mobile turn admission denied$"):
            self.admit(thread=self.other)
        self.assertEqual(self.binding_rows(self.store), [])
        self.assertIsNotNone(self.store.claim_turn(self.other, self.op, now=BASE)["attempt_id"])
        separate = str(uuid4())
        self.assertTrue(self.admit(op=separate)["created"])
        with self.assertRaisesRegex(ValueError, "^turn ID cannot be reused"):
            self.store.begin_turn(self.thread, separate, TEXT, now=BASE)
        for kwargs in ({}, {"retry": True, "expected_attempts": 0}):
            with self.assertRaisesRegex(ValueError, "^unknown turn in this conversation$"):
                self.store.claim_turn(self.thread, separate, now=BASE, **kwargs)
        self.assertEqual(self.store.tracked_turns(self.thread, now=BASE), [])
        self.assertEqual(self.store.turn_status(self.thread, separate, now=BASE)["attempts"], 0)
        self.assertEqual(self.binding_rows(self.store), [(separate, A)])

    def test_interrupted_binding_reverts_message_and_old_turn_supersession(self):
        old = str(uuid4())
        previous = self.store.begin_turn(self.thread, old, "旧合成原话", now=BASE)["turn"]
        original_insert = self.store._insert

        def interrupt(table, **record):
            if table == "mobile_turn_origins":
                raise sqlite3.OperationalError("synthetic interruption before binding")
            return original_insert(table, **record)

        with patch.object(self.store, "_insert", side_effect=interrupt):
            with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic interruption"):
                self.admit()
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.binding_rows(reopened), [])
            self.assertEqual(reopened.history(self.thread), [previous["user_message"]])
            self.assertEqual(reopened.turn_status(self.thread, old, now=BASE), previous)
            with self.assertRaisesRegex(ValueError, "^unknown turn"):
                reopened.turn_status(self.thread, self.op, now=BASE)
            self.assertTrue(self.admit(store=reopened)["created"])
            self.assertEqual(reopened.turn_status(self.thread, old, now=BASE)["state"], "superseded")
            self.assertEqual(len(reopened.history(self.thread)), 2)

    def test_expired_exact_replay_does_not_extend_or_rebind(self):
        self.admit()
        at = BASE + TURN_TTL
        with closing(AssistantStore(self.path)) as reopened:
            self.assertEqual(self.admit(store=reopened, now=at), {"created": False, "state": "expired"})
            with self.assertRaisesRegex(ValueError, "^mobile turn admission denied$"):
                self.admit(store=reopened, binding=B, now=at)
            self.assertEqual(reopened.history(self.thread)[0]["text"], TEXT)
            self.assertEqual(len(reopened.history(self.thread)), 1)
            self.assertEqual(self.binding_rows(reopened), [(self.op, A)])

    def test_across_connections_simultaneous_same_binding_writes_once(self):
        start, results, errors = Barrier(2), [], []
        with closing(AssistantStore(self.path)) as reopened:
            def write(store):
                try:
                    start.wait(timeout=4)
                    results.append(self.admit(store=store))
                except Exception as exc:
                    errors.append(exc)

            threads = [Thread(target=write, args=(owner,), daemon=True)
                       for owner in (self.store, reopened)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(errors, [])
            self.assertCountEqual(results, [{"created": True, "state": "pending"},
                                            {"created": False, "state": "pending"}])
            self.assertEqual(self.binding_rows(reopened), [(self.op, A)])
            self.assertEqual(len(reopened.history(self.thread)), 1)


if __name__ == "__main__":
    unittest.main()
