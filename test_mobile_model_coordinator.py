"""Actual SQLite lifecycle with synthetic local providers and authority only."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from queue import Queue
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest
from uuid import uuid4

from assistant_store import AssistantStore, TURN_LEASE
from mobile_model_context import SelectedPriorUserText
from mobile_model_coordinator import MobileModelCoordinator, TrustedMobileModelRequest


A = b"a" * 32
B = b"b" * 32
REFRESHED = b"r" * 32
REPLY = "合成模型答复，不出现在回执。"


class MobileModelCoordinatorTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = str(Path(directory) / "assistant.sqlite")
        self.store = self.open_store()
        self.a = self.store.new_thread("合成甲")["id"]
        self.b = self.store.new_thread("合成乙")["id"]
        self.authorized = {self.a: {A, B}, self.b: {B}}
        self.gate = Lock()
        self.now = 10
        self.seen = []
        self.store.save_memory("不准读取的私人合成记忆")

    def open_store(self):
        store = AssistantStore(self.path)
        self.addCleanup(store.close)
        return store

    @contextmanager
    def probe(self, request):
        if not self.gate.locked():
            raise AssertionError("authority probe outside the shared gate")
        yield request.origin_binding if request.origin_binding in self.authorized[request.thread_id] else None

    def provider(self, context):
        if self.gate.locked():
            raise AssertionError("provider called under the shared gate")
        self.seen.append((tuple(map(dict, context.history)), context.memory))
        return REPLY

    def coordinator(self, **changes):
        config = {"store": self.store, "authority_gate": self.gate, "authorize": self.probe,
                  "local_provider": self.provider, "clock": lambda: self.now, "enabled": True}
        return MobileModelCoordinator(**{**config, **changes})

    def request(self, thread=None, token=A, *, message="合成的实际手机请求"):
        return TrustedMobileModelRequest(thread or self.a, str(uuid4()), message, token)

    def message_rows(self, thread=None):
        with self.store._tx():
            return [tuple(row) for row in self.store._db.execute(
                "SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                (thread or self.a,)).fetchall()]

    def pending(self, request, *, store=None, now=None):
        store = self.store if store is None else store
        return store.begin_mobile_model_turn(request.thread_id, request.operation_id, request.text,
                                             origin_binding=request.origin_binding, now=now)

    def claimed(self, request, *, store=None, expected=0, now=None):
        store = self.store if store is None else store
        return store.claim_mobile_model_turn(request.thread_id, request.operation_id,
                                             origin_binding=request.origin_binding,
                                             expected_attempts=expected, now=now)

    def test_disabled_and_invalid_requests_leave_no_rows(self):
        request = self.request()
        self.assertIsNone(self.coordinator(enabled=False).submit(request))
        self.assertIsNone(self.coordinator(enabled=1).submit(request))
        service = self.coordinator()
        for invalid in ({"thread_id": self.a}, replace(request, origin_binding=b"wrong"),
                        replace(request, text=""), replace(request, text="\ud800"),
                        replace(request, prior_user_texts=(object(),)),
                        replace(request, operation_id="not a canonical operation"),
                        replace(request, origin_binding=REFRESHED)):
            self.assertIsNone(service.submit(invalid))
        with self.gate:
            self.assertIsNone(service.submit(request))
        self.assertEqual(self.message_rows(), [])
        self.assertEqual(self.seen, [])
        self.assertIsNone(service.status(request))

    def test_two_live_bindings_do_not_share_a_receipt_or_retained_context(self):
        blocked = self.request(self.a, A, message="甲的已授权消息")
        neighbor = self.request(self.b, B, message="乙的已授权消息")
        first = self.coordinator()
        done = {"state": "complete", "attempts": 1, "retryable": False}
        self.assertEqual(first.submit(blocked), done)
        self.assertEqual(first.submit(neighbor), done)
        self.assertEqual(first.status(blocked), done)
        self.assertEqual(first.submit(blocked), done)  # exact replay returns only an ack
        self.assertNotIn(REPLY, repr(done))
        self.assertIsNone(first.status(replace(blocked, origin_binding=B)))
        self.assertIsNone(first.status(replace(blocked, text="改过的消息")))
        self.assertIsNone(first.submit(replace(blocked, thread_id=self.b, origin_binding=B)))
        self.assertEqual(self.seen, [(({"role": "user", "text": blocked.text},), ()),
                                     (({"role": "user", "text": neighbor.text},), ())])
        for item in (blocked, neighbor):
            self.assertEqual(self.message_rows(item.thread_id), [("user", item.text), ("assistant", REPLY)])

    def test_only_explicitly_selected_exact_prior_user_text_enters_local_provider(self):
        earlier = self.request(message="可以单独授权的历史合成文本")
        self.pending(earlier)
        with self.store._tx():
            old = self.store._turn_row(self.a, earlier.operation_id)
        grant = SelectedPriorUserText(old["user_message_id"], sha256(earlier.text.encode()).hexdigest())
        request = replace(self.request(), prior_user_texts=(grant,))
        self.assertEqual(self.coordinator().submit(request)["state"], "complete")
        self.assertEqual(self.seen, [(({"role": "user", "text": earlier.text},
                                      {"role": "user", "text": request.text}), ())])
        mismatch = replace(self.request(), prior_user_texts=(replace(grant, text_sha256="0" * 64),))
        self.assertIsNone(self.coordinator().submit(mismatch))
        self.assertEqual(len(self.seen), 1)

    def test_revoke_and_regrant_during_blocked_provider_is_immediate_and_prevents_write(self):
        entered, resume, revoked = Event(), Event(), Event()
        result = Queue()
        request = self.request()
        def slow(context):
            if self.gate.locked():
                return ""
            entered.set()
            if not resume.wait(3):
                return ""
            return self.provider(context)
        service = self.coordinator(local_provider=slow)
        worker = Thread(target=lambda: result.put(service.submit(request)), daemon=True)
        worker.start()
        def revoke():
            with self.gate:
                self.authorized[self.a].remove(A)
                self.authorized[self.a].add(REFRESHED)
                # A real second SQLite owner can write while inference blocks.
                other = self.open_store()
                other.save_memory("合成的并发本机关联更新")
                revoked.set()
        owner = Thread(target=revoke, daemon=True)
        try:
            self.assertTrue(entered.wait(2))
            owner.start()
            self.assertTrue(revoked.wait(2), "provider held authority or workspace transaction")
            self.assertTrue(result.empty())
            self.assertIsNone(service.status(request))
            self.assertIsNone(service.status(replace(request, origin_binding=REFRESHED)))
        finally:
            resume.set()
            worker.join(3)
            if owner.ident is not None:
                owner.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(owner.is_alive())
        self.assertIsNone(result.get(timeout=2))
        self.assertEqual(self.message_rows(), [("user", request.text)])

    def test_restart_never_resumes_and_explicit_continuation_uses_exact_count_and_text(self):
        request = self.request()
        earlier = datetime.now(timezone.utc) - TURN_LEASE - timedelta(seconds=2)
        self.pending(request, now=earlier)
        occupied = self.claimed(request, now=earlier)
        self.assertIsNotNone(occupied["attempt_id"])
        later = self.open_store()
        restarted = self.coordinator(store=later)
        self.assertEqual(restarted.status(request), {"state": "unknown", "attempts": 1, "retryable": True})
        self.assertEqual(restarted.submit(request)["state"], "unknown")
        self.assertEqual(restarted.resume(request, expected_attempts=0)["attempts"], 1)
        self.assertIsNone(restarted.resume(replace(request, text="改过的消息"), expected_attempts=1))
        self.assertIsNone(restarted.resume(self.request(), expected_attempts=0))
        self.assertEqual(self.message_rows(), [("user", request.text)])
        self.assertEqual(self.seen, [])
        self.assertEqual(restarted.resume(request, expected_attempts=1),
                         {"state": "complete", "attempts": 2, "retryable": False})
        self.assertEqual(self.message_rows(), [("user", request.text), ("assistant", REPLY)])
        self.assertEqual(len(self.seen), 1)

    def test_old_result_cannot_commit_after_real_attempt_retry_or_supersession(self):
        old = self.request()
        next_request = self.request()
        future = datetime.now(timezone.utc) + TURN_LEASE + timedelta(seconds=3)
        new_attempt = []
        another = self.open_store()
        def replace_while_inference(_context):
            with self.gate:
                new_attempt.append(self.claimed(old, store=another, expected=1, now=future))
            return REPLY
        self.assertIsNone(self.coordinator(local_provider=replace_while_inference).submit(old))
        self.assertIsNotNone(new_attempt[0]["attempt_id"])
        self.assertEqual(self.message_rows(), [("user", old.text)])
        self.assertEqual(self.coordinator().status(old)["attempts"], 2)
        def supersede_while_inference(_context):
            with self.gate:
                self.pending(replace(self.request(), origin_binding=B), store=another)
            return REPLY
        self.assertIsNone(self.coordinator(local_provider=supersede_while_inference).submit(next_request))
        self.assertTrue(all(role == "user" for role, _ in self.message_rows()))
        self.assertEqual(self.coordinator().status(next_request)["state"], "superseded")

    def test_short_authority_context_spans_store_writes_but_not_provider(self):
        reservation = Lock()
        watched = []
        @contextmanager
        def authorize(request):
            self.assertTrue(self.gate.locked())
            with reservation:
                yield request.origin_binding
        def observe(action, table, _arg, _db, _trigger):
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE) and table in (
                    "assistant_messages", "assistant_turn_operations", "assistant_mobile_turn_origins"):
                watched.append((table, self.gate.locked(), reservation.locked()))
            return sqlite3.SQLITE_OK
        def verify_local_provider(context):
            self.assertFalse(reservation.locked())
            return self.provider(context)
        self.store._db.set_authorizer(observe)
        try:
            result = self.coordinator(authorize=authorize,
                                      local_provider=verify_local_provider).submit(self.request())
        finally:
            self.store._db.set_authorizer(None)
        self.assertEqual(result["state"], "complete")
        self.assertTrue(any(table == "assistant_messages" for table, _, _ in watched))
        self.assertTrue(all(gated and reserved for _, gated, reserved in watched))

    def test_final_separate_authority_check_runs_after_model_boundary(self):
        calls = []
        request = self.request()
        @contextmanager
        def authorize(asked):
            calls.append(asked == request)
            # Admission, provider preflight, provider result, final save.
            yield asked.origin_binding if len(calls) < 4 else None
        self.assertIsNone(self.coordinator(authorize=authorize).submit(request))
        self.assertEqual(calls, [True] * 4)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.message_rows(), [("user", request.text)])

    def test_provider_deadline_is_not_reported_as_success(self):
        request = self.request()
        def late(_):
            self.now = 20  # exact configured monotonic deadline (10 + 10)
            return REPLY
        service = self.coordinator(local_provider=late, budget_seconds=10)
        self.assertIsNone(service.submit(request))
        self.assertEqual(service.status(request)["state"], "running")
        self.assertEqual(self.message_rows(), [("user", request.text)])


if __name__ == "__main__":
    unittest.main()
