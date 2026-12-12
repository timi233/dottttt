"""Real local SQLite, real abrupt child process exits, no socket or actual model."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, TURN_LEASE
from evidence.mobile.outbound_coordinator_fixture import Dispatch, FixtureIdentities, FixtureScope, State, open_fixture
from evidence.mobile.outbound_desktop_handoff_fixture import FixtureApproval, SavedAck, open_adapter, open_fixture_owner


NOW = datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)
PROMPT = "一条确切的合成问题"
REPLY = "一条确切的合成回复"
HASH = sha256(PROMPT.encode()).digest()
OWNER = b"a" * 32


def compose(store, scope, provider, *, epoch=1, owner_ref=OWNER, now=lambda: NOW):
    issuer = object()
    owner = open_fixture_owner(enabled=True, store=store, scope=scope,
        owner_identity=issuer, verified_fixture_owner=owner_ref, prompt_sha256=HASH)
    assert owner is not None
    approval = FixtureApproval(scope, HASH, owner_ref, epoch)
    handle = owner.approve(issuer, approval, confirmed=True)
    assert handle is not None
    adapter = open_adapter(enabled=True, store=store, owner=owner, now=now, synthetic_provider=provider)
    assert adapter is not None
    return owner, issuer, handle, adapter


def crash(idle_db, thread, operation, mode):
    scope = FixtureScope("synthetic-workspace", "synthetic-phone", thread, operation)
    store = AssistantStore(idle_db)

    def provider(text):
        assert text == PROMPT
        if mode == "provider":
            os._exit(42)
        return REPLY

    _, _, grant, adapter = compose(store, scope, provider)
    if mode == "save":
        original = store.begin_mobile_model_turn

        def save_then_exit(*args, **kwargs):
            assert original(*args, **kwargs) == {"created": True, "state": "pending"}
            os._exit(41)  # committed, but acknowledgement has not yet left this process

        store.begin_mobile_model_turn = save_then_exit
    if mode == "claim":
        original = store.claim_mobile_model_turn

        def claim_then_exit(*args, **kwargs):
            settled = original(*args, **kwargs)
            assert settled["attempt_id"] and settled["ack"]["attempts"] == 1
            os._exit(44)  # claimed, but the provider has not been invoked

        store.claim_mobile_model_turn = claim_then_exit
    admitted = adapter.accept(grant, scope, Dispatch(object(), PROMPT))
    assert admitted.ack == SavedAck("saved_not_started", False)
    assert adapter.run_fresh(grant, scope, PROMPT, admitted._fresh) == "complete"
    os._exit(43)  # completed and committed, no status/reply acknowledgement sent


class DurableDesktopHandoffEvidence(unittest.TestCase):
    def setUp(self):
        self.room = Path(self.enterContext(TemporaryDirectory(prefix="dot-outbound-synthetic-")))
        self.db = self.room / "assistant.sqlite"
        self.store = self.app()
        thread = self.store.new_thread("选定合成会话")["id"]
        self.other_thread = self.store.new_thread("不应出现在回执中的别的会话")["id"]
        self.store.append(self.other_thread, "user", "OTHER-THREAD")
        self.scope = FixtureScope("synthetic-workspace", "synthetic-phone", thread, str(uuid4()))
        self.time = NOW
        self.calls = []

    def app(self):
        store = AssistantStore(self.db)
        self.addCleanup(store.close)
        return store

    def provider(self, text):
        self.calls.append(text)
        return REPLY

    def pinned(self, store=None, **overrides):
        return compose(store or self.store, overrides.pop("scope", self.scope),
                       overrides.pop("provider", self.provider), now=lambda: self.time, **overrides)

    def deliver(self, adapter, grant, scope=None, text=PROMPT):
        return adapter.accept(grant, scope or self.scope, Dispatch(object(), text))

    def persisted(self, scope=None):
        scope = scope or self.scope
        db = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            turn = db.execute("""SELECT t.state,t.attempts FROM assistant_turn_operations t
                                   JOIN assistant_mobile_turn_origins o ON o.operation_id=t.id
                                   WHERE t.id=? AND t.thread_id=?""", (scope.turn, scope.thread)).fetchone()
            messages = db.execute("""SELECT role,text FROM assistant_messages
                                       WHERE thread_id=? ORDER BY rowid""", (scope.thread,)).fetchall()
            return turn, messages
        finally:
            db.close()

    def test_actual_coordinator_ack_occurs_after_independently_visible_durable_save(self):
        owner, issuer, grant, adapter = self.pinned()
        ids = FixtureIdentities(object(), object(), object())
        coordinator = open_fixture(enabled=True, scope=self.scope, verified=ids, clock=lambda: 1_000)
        generation = coordinator.grant(ids.owner, self.scope, confirmed=True)
        link = coordinator.phone_connect(ids.phone, self.scope, generation).link
        lease = coordinator.desktop_connect(ids.desktop, self.scope, generation)
        coordinator.submit(ids.phone, self.scope, generation, link, PROMPT)
        dispatch = coordinator.claim(ids.desktop, self.scope, generation, lease)
        self.assertEqual(coordinator.status(ids.phone, self.scope, generation, link).state, State.UNCONFIRMED)
        self.assertEqual(self.persisted(), (None, []))

        # Stop all possible ambient I/O by the evidence adapter. App SQLite
        # operations and the separately authorized fixture state still run.
        with patch("socket.socket", side_effect=AssertionError("fixture must never open a socket")):
            admitted = adapter.accept(grant, self.scope, dispatch)
            self.assertEqual(admitted.ack, SavedAck("saved_not_started", False))
            self.assertEqual(self.persisted(), (("pending", 0), [("user", PROMPT)]))
            self.assertNotIn(PROMPT, repr(admitted.ack))
            self.assertNotIn(self.scope.turn, repr(admitted.ack))
            self.assertEqual(self.calls, [])
            self.assertTrue(coordinator.confirm_saved(ids.desktop, self.scope, generation, lease, dispatch.claim))
            self.assertEqual(coordinator.status(ids.phone, self.scope, generation, link).state, State.PROCESSING)
            self.assertTrue(coordinator.begin_model(ids.desktop, self.scope, generation, lease, dispatch.claim))
            self.assertEqual(adapter.run_fresh(grant, self.scope, PROMPT, admitted._fresh), "complete")
            self.assertEqual(self.persisted(), (("complete", 1), [("user", PROMPT), ("assistant", REPLY)]))
            reply = adapter.read(grant, self.scope, PROMPT)
            self.assertEqual(reply, REPLY)
            self.assertTrue(coordinator.finish(ids.desktop, self.scope, generation, lease, dispatch.claim, reply))
            self.assertEqual(coordinator.read(ids.phone, self.scope, generation, link).text, REPLY)

        replay = adapter.accept(grant, self.scope, dispatch)
        self.assertEqual(replay.ack, SavedAck("complete", True))
        self.assertIsNone(replay._fresh)
        self.assertIsNone(adapter.run_fresh(grant, self.scope, PROMPT, admitted._fresh))
        self.assertEqual(self.calls, [PROMPT])
        self.assertTrue(owner.revoke(issuer, grant, confirmed=True))
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT))

    def test_disabled_wrong_untrusted_fields_and_actual_insertion_failure_have_no_receipt_or_model(self):
        owner, issuer, grant, adapter = self.pinned()
        self.assertIsNone(open_adapter(store=self.store, owner=owner, synthetic_provider=self.provider))
        self.assertIsNone(open_fixture_owner(store=self.store, scope=self.scope))
        invalid = FixtureApproval(self.scope, HASH, OWNER, 2)
        self.assertIsNone(owner.approve(object(), invalid, confirmed=True))
        self.assertIsNone(owner.approve(issuer, invalid, confirmed=1))
        self.assertIsNone(adapter.accept(grant, self.scope, {"claim": object(), "text": PROMPT}))
        self.assertIsNone(adapter.accept(grant, self.scope, Dispatch("wire-token", PROMPT)))
        self.assertIsNone(self.deliver(adapter, grant, text=PROMPT + " "))
        self.assertIsNone(self.deliver(adapter, grant, text="另一个哈希"))
        self.assertIsNone(self.deliver(adapter, object()))
        for field in ("workspace", "device", "thread", "turn"):
            self.assertIsNone(self.deliver(adapter, grant, replace(self.scope, **{field: "other"})))
        with self.store._tx(True):
            self.store._db.execute("""CREATE TRIGGER block_fixture_origin BEFORE INSERT ON assistant_mobile_turn_origins
                                      BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
        self.assertIsNone(self.deliver(adapter, grant))
        self.assertEqual(self.persisted(), (None, []))
        self.assertEqual(self.calls, [])
        self.assertIsNone(adapter.status(grant, self.scope, PROMPT))

    def start_child(self, mode):
        run = subprocess.run([sys.executable, "-B", "-m", "evidence.mobile.test_outbound_desktop_handoff_fixture",
            "--child", str(self.db), self.scope.thread, self.scope.turn, mode],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=12, check=False)
        self.assertEqual(run.returncode, {"save": 41, "provider": 42, "complete": 43, "claim": 44}[mode],
                         run.stderr)

    def replay_after_child(self, state):
        _, _, grant, adapter = self.pinned(self.app())
        before = self.persisted()
        self.assertEqual(adapter.status(grant, self.scope, PROMPT), state)
        exact = self.deliver(adapter, grant)
        self.assertEqual(exact.ack, SavedAck(state, True))
        self.assertIsNone(exact._fresh)
        self.assertIsNone(adapter.run_fresh(grant, self.scope, PROMPT, exact._fresh))
        self.assertIsNone(adapter.run_fresh(grant, self.scope, PROMPT, object()))
        self.assertIsNone(self.deliver(adapter, grant, text=PROMPT + "改"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.persisted(), before)
        return adapter, grant

    def test_abrupt_process_exit_after_user_save_no_receipt_lost_duplication_no_auto_resume(self):
        self.start_child("save")
        self.assertEqual(self.persisted(), (("pending", 0), [("user", PROMPT)]))
        adapter, grant = self.replay_after_child("saved_not_started")
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT))

    def test_abrupt_process_exit_immediately_after_durable_claim_does_not_run_it_on_reconnect(self):
        self.start_child("claim")
        self.assertEqual(self.persisted(), (("running", 1), [("user", PROMPT)]))
        adapter, grant = self.replay_after_child("dispatch_unconfirmed")
        self.time += TURN_LEASE
        self.assertEqual(adapter.status(grant, self.scope, PROMPT), "unknown")
        self.assertEqual(self.deliver(adapter, grant).ack, SavedAck("unknown", True))
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT))
        self.assertEqual(self.persisted(), (("running", 1), [("user", PROMPT)]))
        self.assertEqual(self.calls, [])

    def test_abrupt_process_exit_during_provider_retains_one_attempt_no_restart_dispatch(self):
        self.start_child("provider")
        self.assertEqual(self.persisted(), (("running", 1), [("user", PROMPT)]))
        adapter, grant = self.replay_after_child("dispatch_unconfirmed")
        self.time += TURN_LEASE
        self.assertEqual(adapter.status(grant, self.scope, PROMPT), "unknown")
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT))
        self.assertEqual(self.calls, [])

    def test_commit_ack_loss_after_subprocess_completed_exact_same_owner_can_read_but_not_repeat(self):
        self.start_child("complete")
        self.assertEqual(self.persisted(), (("complete", 1), [("user", PROMPT), ("assistant", REPLY)]))
        adapter, grant = self.replay_after_child("complete")
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT+"\n"))
        self.assertEqual(adapter.read(grant, self.scope, PROMPT), REPLY)
        self.assertEqual(adapter.read(grant, self.scope, PROMPT), REPLY)
        self.assertEqual(self.calls, [])

    def test_same_file_second_connection_foreign_workspace_device_or_owner_cannot_read_or_replay(self):
        original_owner, issuer, grant, initial = self.pinned()
        saved = self.deliver(initial, grant)
        self.assertEqual(initial.run_fresh(grant, self.scope, PROMPT, saved._fresh), "complete")
        foreign_store = self.app()
        self.assertEqual(self.persisted(), (("complete", 1), [("user", PROMPT), ("assistant", REPLY)]))
        self.assertTrue(original_owner.revoke(issuer, grant, confirmed=True))
        self.assertIsNone(initial.read(grant, self.scope, PROMPT))
        changed = original_owner.approve(
            issuer, FixtureApproval(self.scope, HASH, OWNER, 2), confirmed=True)
        self.assertIsNotNone(changed)
        self.assertIsNone(initial.status(changed, self.scope, PROMPT))
        self.assertIsNone(initial.read(changed, self.scope, PROMPT))
        self.assertIsNone(self.deliver(initial, changed))
        for opts in ({"owner_ref": b"z"*32}, {"epoch": 2}, {"scope": replace(self.scope, workspace="different")},
                     {"scope": replace(self.scope, device="different")}, {"scope": replace(self.scope, thread=self.other_thread)}):
            _, _, outsider, candidate = self.pinned(foreign_store, **opts)
            scope = opts.get("scope", self.scope)
            self.assertIsNone(candidate.status(outsider, scope, PROMPT))
            self.assertIsNone(candidate.read(outsider, scope, PROMPT))
            self.assertIsNone(self.deliver(candidate, outsider, scope))
        self.assertEqual(self.persisted(), (("complete", 1), [("user", PROMPT), ("assistant", REPLY)]))
        self.assertEqual(self.calls, [PROMPT])

    def test_revocation_during_real_claimed_synthetic_call_drops_late_publish_and_preserves_user(self):
        started, finish = Event(), Event()

        def blocked(text):
            self.calls.append(text)
            started.set()
            if not finish.wait(3):
                raise AssertionError("evidence never released provider")
            return REPLY

        owner, issuer, grant, adapter = self.pinned(provider=blocked)
        saved = self.deliver(adapter, grant)
        with ThreadPoolExecutor(max_workers=1) as runner:
            pending = runner.submit(adapter.run_fresh, grant, self.scope, PROMPT, saved._fresh)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(adapter.status(grant, self.scope, PROMPT), "processing")
                self.assertEqual(self.persisted(), (("running", 1), [("user", PROMPT)]))
                self.assertTrue(owner.revoke(issuer, grant, confirmed=True))
            finally:
                finish.set()
            self.assertIsNone(pending.result(2))
        self.assertIsNone(adapter.read(grant, self.scope, PROMPT))
        self.assertEqual(self.persisted(), (("running", 1), [("user", PROMPT)]))
        self.assertEqual(self.calls, [PROMPT])

    def test_completion_loses_to_newer_desktop_input_or_expiry_without_a_model_retry(self):
        for timing, status in (("new_input", "superseded"), ("lease", "unknown")):
            with self.subTest(timing=timing):
                scope = FixtureScope(self.scope.workspace, self.scope.device,
                    self.store.new_thread("合成隔离会话")["id"], str(uuid4()))
                started, release = Event(), Event()
                self.time = NOW

                def provider(prompt):
                    self.assertEqual(prompt, PROMPT)
                    started.set()
                    if not release.wait(3):
                        raise AssertionError("fixture callback did not get released")
                    return REPLY

                _, _, grant, adapter = self.pinned(scope=scope, provider=provider)
                admitted = self.deliver(adapter, grant, scope)
                with ThreadPoolExecutor(max_workers=1) as worker:
                    complete = worker.submit(adapter.run_fresh, grant, scope, PROMPT, admitted._fresh)
                    try:
                        self.assertTrue(started.wait(2))
                        if timing == "new_input":
                            self.app().append(scope.thread, "user", "DESKTOP NEWER")
                        else:
                            self.time += TURN_LEASE
                    finally:
                        release.set()
                    self.assertIsNone(complete.result(2))
                self.assertEqual(adapter.status(grant, scope, PROMPT), status)
                self.assertIsNone(adapter.read(grant, scope, PROMPT))
                self.assertEqual(self.persisted(scope)[0], ("running", 1))
                self.assertFalse(any(role == "assistant" for role, _ in self.persisted(scope)[1]))
                self.assertIsNone(self.deliver(adapter, grant, scope)._fresh)

    def test_committed_reply_loses_current_receipt_scope_on_newer_desktop_input(self):
        owner, issuer, grant, adapter = self.pinned()
        authority_shared = open_adapter(enabled=True, store=self.app(), owner=owner,
            synthetic_provider=self.provider, now=lambda: self.time)
        admitted = self.deliver(adapter, grant)
        self.assertEqual(adapter.run_fresh(grant, self.scope, PROMPT, admitted._fresh), "complete")
        self.assertEqual(authority_shared.read(grant, self.scope, PROMPT), REPLY)
        self.app().append(self.scope.thread, "user", "DESKTOP NEWER")
        self.assertEqual(adapter.status(grant, self.scope, PROMPT), "superseded")
        self.assertIsNone(authority_shared.read(grant, self.scope, PROMPT))
        self.assertTrue(owner.revoke(issuer, grant, confirmed=True))
        self.assertIsNone(authority_shared.status(grant, self.scope, PROMPT))
        self.assertEqual(self.persisted()[1], [("user", PROMPT), ("assistant", REPLY), ("user", "DESKTOP NEWER")])

    def test_two_real_connections_compete_one_durable_fresh_permit_and_one_model_call(self):
        one = self.pinned()
        two = self.pinned(self.app())  # same explicitly injected verified fixture approval, different gates
        ready = Barrier(2)

        def runner(trusted):
            _, _, grant, adapter = trusted
            ready.wait(3)
            admission = self.deliver(adapter, grant)
            result = adapter.run_fresh(grant, self.scope, PROMPT, admission._fresh)
            return admission.ack, result

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = tuple(workers.map(runner, (one, two)))
        self.assertEqual([result for _, result in results].count("complete"), 1)
        self.assertEqual([ack.duplicate for ack, _ in results].count(False), 1)
        self.assertEqual(self.persisted(), (("complete", 1), [("user", PROMPT), ("assistant", REPLY)]))
        self.assertEqual(self.calls, [PROMPT])


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--child":
        crash(*sys.argv[2:])
    else:
        unittest.main(verbosity=2)
