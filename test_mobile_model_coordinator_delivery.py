"""Coordinator reply delivery with actual local pairing, consent and SQLite only."""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore, TURN_LEASE, TURN_TTL
from mobile_grants import MobileGrantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_model_coordinator import (
    MobileModelCoordinator, TrustedMobileCompletedReplyRequest, TrustedMobileModelRequest,
    _LiveMobileDispatches,
)
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from server import Workbench


PROMPT = "合成手机问题，不返回原始输入。"
REPLY = "一条合成答复，不公开会话信息。"
KEY = bytes(range(32))


class CoordinatorDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.app = self.open_app()
        self.thread = self.app.new_thread("合成对话")["id"]
        self.mobile = MobileSessionStore(self.folder / "mobile.sqlite", "coordinator-delivery")
        self.grants = MobileGrantStore(self.mobile)
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:4443")
        self.guard = self.make_guard(self.grants)
        self.gate = Lock()
        self.dispatches = _LiveMobileDispatches()

    def open_app(self):
        app = AssistantStore(str(self.folder / "app.sqlite"))
        self.addCleanup(app.close)
        return app

    def make_guard(self, grants):
        return MobileModelLiveConsent(grants, endpoint=self.endpoint, binding_key=KEY, enabled=True)

    def pair(self, thread=None, *, mobile=None, grants=None, guard=None):
        thread = self.thread if thread is None else thread
        mobile = self.mobile if mobile is None else mobile
        grants = self.grants if grants is None else grants
        guard = self.guard if guard is None else guard
        invitation = mobile.claim_invite(mobile.new_invite())
        self.assertTrue(mobile.approve_pair(mobile.pending_pair().pair_id, invitation.comparison_code))
        device = mobile.redeem_claim(invitation.claim_secret)
        self.assertTrue(grants.replace(device.device_id, thread_ids=frozenset({thread})))
        decision = guard.grant_send(device.device_id, thread, confirmed=True)
        return device, self.authority(device, thread, decision.reference, guard)

    def authority(self, device, thread, reference, guard):
        with guard.submission(received_on=self.endpoint, origin=self.endpoint.origin,
                              session_secret=device.session_secret, csrf_secret=device.csrf_secret,
                              thread_id=thread, consent_reference=reference) as current:
            self.assertIsNotNone(current)
        return current

    def service(self, authority, *, app=None, guard=None, enabled=True, reservation=None, tracking=False,
                clock=monotonic):
        app = self.app if app is None else app
        guard = self.guard if guard is None else guard
        reservation = Lock() if reservation is None else reservation

        @contextmanager
        def authorize(request):
            self.assertTrue(self.gate.locked())
            if request.thread_id != authority._thread_id:
                yield None
                return
            with reservation, guard.revalidate(authority) as current:
                yield current.origin_binding if current is not None else None

        provider = LoopbackMobileTextProvider("fixture", enabled=True) if tracking else self.no_provider
        return MobileModelCoordinator(app, authority_gate=self.gate, authorize=authorize,
                                      local_provider=provider, enabled=enabled, clock=clock,
                                      _dispatches=self.dispatches if tracking else None)

    @staticmethod
    def no_provider(_):
        raise AssertionError("reply reads must not invoke any provider")

    def request(self, authority, *, thread=None, operation=None):
        return TrustedMobileCompletedReplyRequest(
            self.thread if thread is None else thread, operation or str(uuid4()),
            PROMPT, authority.origin_binding)

    def write(self, request, authority, *, app=None, guard=None, at=None, retry=False):
        app = self.app if app is None else app
        guard = self.guard if guard is None else guard
        at = datetime.now(timezone.utc) if at is None else at
        with guard.revalidate(authority) as live:
            self.assertIs(live, authority)
            flags = {"origin_binding": live.origin_binding}
            self.assertEqual(app.begin_mobile_model_turn(request.thread_id, request.operation_id,
                request.original_prompt, now=at, **flags)["state"], "pending")
            claim = app.claim_mobile_model_turn(request.thread_id, request.operation_id,
                expected_attempts=0, now=at, **flags)
            self.assertIsNotNone(claim["attempt_id"])
            if retry:
                at += TURN_LEASE
                claim = app.claim_mobile_model_turn(request.thread_id, request.operation_id,
                    expected_attempts=1, now=at, **flags)
                self.assertEqual(claim["ack"]["attempts"], 2)
            ack = app.complete_mobile_model_turn(request.thread_id, request.operation_id,
                                                  claim["attempt_id"], REPLY, now=at, **flags)
        self.assertEqual(ack, {"state": "complete", "attempts": 2 if retry else 1, "retryable": False})

    def test_running_receipt_is_exact_read_only_and_requires_a_live_grant(self):
        device, a = self.pair()
        _, b = self.pair()
        request = self.request(a)
        check = self.service(a, tracking=True).original_reply_in_progress
        args = (request.thread_id, request.operation_id)
        self.assertFalse(check(request))
        self.app.begin_mobile_model_turn(*args, PROMPT, origin_binding=a.origin_binding)
        self.assertFalse(check(request))  # Not claimed yet.
        claim = self.app.claim_mobile_model_turn(*args, expected_attempts=0, origin_binding=a.origin_binding)
        before = self.app.turn_status(*args)
        self.assertFalse(check(request))  # A bare lease (e.g. review, restart) is not evidence of dispatch.
        dispatch = (*args, claim["attempt_id"])
        now = monotonic()
        self.dispatches.add(dispatch, now - 2, now - 1)
        self.assertFalse(check(request))  # Expired runtime budget, even with a live lease.
        self.dispatches.add(dispatch, now, now + 5)
        self.assertFalse(self.service(a).original_reply_in_progress(request))  # No shared process tracker.
        self.assertTrue(check(request))
        self.assertFalse(check(replace(request, original_prompt=PROMPT + " ")))
        self.assertFalse(check(replace(request, operation_id=str(uuid4()))))
        self.assertFalse(self.service(b, tracking=True).original_reply_in_progress(replace(request, origin_binding=b.origin_binding)))
        self.assertFalse(self.service(a, enabled=False, tracking=True).original_reply_in_progress(request))
        with self.gate:
            self.assertFalse(check(request))
        self.assertEqual(self.app.turn_status(*args), before)
        self.dispatches.discard(dispatch)
        self.assertFalse(check(request))
        self.dispatches.add(dispatch, now, now + 5)
        self.assertTrue(self.guard.revoke_send(device.device_id, self.thread))
        self.assertFalse(check(request))
        decision = self.guard.grant_send(device.device_id, self.thread, confirmed=True)
        new = self.authority(device, self.thread, decision.reference, self.guard)
        self.assertFalse(self.service(new, tracking=True).original_reply_in_progress(replace(request, origin_binding=new.origin_binding)))
        self.assertEqual(self.app.turn_status(*args), before)

    def test_waiting_is_not_exposed_for_expired_retried_future_or_replaced_attempts(self):
        _, authority = self.pair()
        now = datetime.now(timezone.utc)
        start = tick = 100.0
        service = self.service(authority, tracking=True, clock=lambda: tick)
        # The storage rows and dispatch windows describe deliberately chosen
        # times. Host scheduling and SQLite I/O must not age this test fixture.
        with patch("mobile_model_coordinator.utc", return_value=now.isoformat(timespec="microseconds")):
            for label, at in (("future", now + TURN_LEASE), ("expired", now - TURN_TTL - TURN_LEASE),
                              ("elapsed", now - TURN_LEASE), ("superseded", now), ("deadline", now)):
                with self.subTest(case=label):
                    request = self.request(authority)
                    args = (request.thread_id, request.operation_id)
                    flag = {"origin_binding": authority.origin_binding}
                    self.app.begin_mobile_model_turn(*args, PROMPT, now=at, **flag)
                    claim = self.app.claim_mobile_model_turn(*args, expected_attempts=0, now=at, **flag)
                    self.assertIsNotNone(claim["attempt_id"])
                    self.dispatches.add((*args, claim["attempt_id"]), start, start + 5)
                    if label == "superseded":
                        self.assertTrue(service.original_reply_in_progress(request))
                        self.app.append(self.thread, "user", "合成的新问题")
                    if label == "deadline":
                        tick = start + 4
                        self.assertTrue(service.original_reply_in_progress(request))
                        tick = start + 5
                    self.assertFalse(service.original_reply_in_progress(request))
                    if label == "elapsed":
                        retry = self.app.claim_mobile_model_turn(*args, expected_attempts=1, now=now, **flag)
                        self.assertEqual(retry["ack"]["state"], "running")
                        self.dispatches.add((*args, retry["attempt_id"]), start, start + 5)
                        self.assertFalse(service.original_reply_in_progress(request))

    def test_exact_completed_text_read_is_distinct_from_status_or_history(self):
        _, authority = self.pair()
        request = self.request(authority)
        reservation = Lock()
        service = self.service(authority, reservation=reservation)
        read = service.read_completed_reply
        self.assertIsNone(read(request, expected_attempts=1))
        with self.guard.revalidate(authority) as live:
            self.app.begin_mobile_model_turn(request.thread_id, request.operation_id, PROMPT,
                                             origin_binding=live.origin_binding)
        self.assertIsNone(read(request, expected_attempts=1))
        self.write(request, authority)
        seen, held = set(), []
        allowed = {"assistant_turn_operations", "assistant_mobile_turn_origins", "assistant_messages"}
        def inspect(action, table, *_):
            if action == sqlite3.SQLITE_READ:
                seen.add(table)
                held.append(self.gate.locked() and reservation.locked())
                return sqlite3.SQLITE_OK if table in allowed else sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION) else sqlite3.SQLITE_DENY
        self.app._db.set_authorizer(inspect)
        try:
            # The exact production ack remains separate; the delivery does not
            # call a dashboard, a broad local turn view, or a provider.
            with patch.object(self.app, "turn_status", side_effect=AssertionError("desktop accessor used")):
                self.assertEqual(read(request, expected_attempts=1), REPLY)
        finally:
            self.app._db.set_authorizer(None)
        self.assertEqual(seen, allowed)
        self.assertTrue(held and all(held) and not reservation.locked() and not self.gate.locked())
        for invalid in (replace(request, original_prompt=PROMPT + " "),
                        replace(request, operation_id=str(uuid4())),
                        TrustedMobileModelRequest(request.thread_id, request.operation_id,
                                                  PROMPT, authority.origin_binding)):
            self.assertIsNone(read(invalid, expected_attempts=1))
        for wrong_count in (0, 2, 4, True, "1"):
            self.assertIsNone(read(request, expected_attempts=wrong_count))

    def test_wrong_binding_busy_revoked_and_disabled_never_enter_app_db_or_provider(self):
        device, a = self.pair()
        _, b = self.pair()
        request = self.request(a)
        self.write(request, a)
        service = self.service(a)
        queries, provider_calls = [], []
        def tripwire(_):
            provider_calls.append(True)
            return "This was not an allowed model attempt."
        with patch.object(service, "_provider", tripwire):
            self.app._db.set_trace_callback(queries.append)
            try:
                self.assertIsNone(self.service(b).read_completed_reply(request, expected_attempts=1))
                self.assertIsNone(self.service(a, enabled=False).read_completed_reply(request, expected_attempts=1))
                with self.gate:
                    self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))
                    self.assertTrue(self.gate.locked())
                self.assertTrue(self.guard.revoke_send(device.device_id, self.thread))
                self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))
                decision = self.guard.grant_send(device.device_id, self.thread, confirmed=True)
                self.assertIsNotNone(decision)
                fresh = self.authority(device, self.thread, decision.reference, self.guard)
                self.assertNotEqual(fresh.origin_binding, a.origin_binding)
                self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))
                self.assertIsNone(self.service(fresh).read_completed_reply(request, expected_attempts=1))
            finally:
                self.app._db.set_trace_callback(None)
        self.assertEqual((queries, provider_calls), ([], []))
        # An authenticated B with its own binding reaches a narrow lookup but
        # still cannot read A's operation, even in the same desktop thread.
        self.assertIsNone(self.service(b).read_completed_reply(
            replace(request, origin_binding=b.origin_binding), expected_attempts=1))
        self.assertEqual(self.app.turn_status(self.thread, request.operation_id)["assistant_message"]["text"], REPLY)

    def test_retry_count_and_expired_id_remain_exact_after_app_reopen(self):
        _, authority = self.pair()
        request = self.request(authority)
        # Simulate an expired first lease without waiting; the retry is
        # durably completed just before real current time.
        first_at = datetime.now(timezone.utc) - TURN_LEASE - timedelta(seconds=3)
        self.write(request, authority, at=first_at, retry=True)
        reopened = self.open_app()
        service = self.service(authority, app=reopened)
        self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))
        self.assertEqual(service.read_completed_reply(request, expected_attempts=2), REPLY)

        another = self.app.new_thread("合成有效期测试")["id"]
        _, old_authority = self.pair(another)
        old = self.request(old_authority, thread=another)
        old_at = datetime.now(timezone.utc) - TURN_TTL - timedelta(seconds=3)
        self.write(old, old_authority, at=old_at)
        expired = self.service(old_authority, app=reopened)
        self.assertIsNone(expired.read_completed_reply(old, expected_attempts=1))
        now = datetime.now(timezone.utc)
        with self.guard.revalidate(old_authority):
            self.assertEqual(reopened.begin_mobile_model_turn(another, old.operation_id, PROMPT,
                  origin_binding=old_authority.origin_binding, now=now),
                  {"created": False, "state": "expired"})
            self.assertIsNone(reopened.claim_mobile_model_turn(another, old.operation_id,
                  origin_binding=old_authority.origin_binding, now=now, expected_attempts=1)["attempt_id"])
        self.assertIsNone(expired.read_completed_reply(old, expected_attempts=1))

    def test_same_thread_corrupt_reply_pointer_or_newer_prompt_is_denied(self):
        _, authority = self.pair()
        earlier = self.app.append(self.thread, "assistant", "Earlier assistant text must not be read")
        request = self.request(authority)
        self.write(request, authority)
        service = self.service(authority)
        self.assertEqual(service.read_completed_reply(request, expected_attempts=1), REPLY)
        with self.app._tx(True):
            row = self.app._turn_row(self.thread, request.operation_id)
            self.app._db.execute("UPDATE assistant_turn_operations SET assistant_message_id=? WHERE id=?",
                                 (earlier["id"], request.operation_id))
        self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))
        with self.app._tx(True):
            self.app._db.execute("UPDATE assistant_turn_operations SET assistant_message_id=? WHERE id=?",
                                 (row["assistant_message_id"], request.operation_id))
        self.app.append(self.thread, "user", "合成的新消息使旧移动回执失效")
        self.assertIsNone(service.read_completed_reply(request, expected_attempts=1))

    def test_real_owner_restart_revokes_then_repair_cannot_read_desktop_reply(self):
        path = self.folder / "app.sqlite"

        def start(app, wb):
            return open_mobile_owner_workspace(enabled=True, assistant=app, workbench=wb,
                private_transport_ready=lambda: True, verify_private_directory=lambda _fixture: True)

        with closing(Workbench(path)) as old_workbench:
            owner = start(self.app, old_workbench)
            self.assertIsNotNone(owner)
            # Disable after the test, but leave the persisted mobile session
            # intact while the original Workbench stops, modeling unclean
            # owner termination before revoke_all rather than a graceful stop.
            self.addCleanup(owner.stop)
            old_guard = self.make_guard(owner._grants)
            _, old = self.pair(mobile=owner._sessions, grants=owner._grants, guard=old_guard)
            request = self.request(old)
            self.write(request, old, guard=old_guard)
            reader = self.service(old, guard=old_guard)
            self.assertEqual(reader.read_completed_reply(request, expected_attempts=1), REPLY)
        self.assertIsNotNone(old_guard.probe(old))

        reopened = self.open_app()
        with closing(Workbench(path)) as reopened_workbench:
            next_owner = start(reopened, reopened_workbench)
            try:
                self.assertEqual(next_owner._sessions.devices(), ())
                self.assertIsNone(old_guard.probe(old))  # actual startup's revoke_all
                self.assertIsNone(reader.read_completed_reply(request, expected_attempts=1))
                next_guard = self.make_guard(next_owner._grants)
                _, new = self.pair(mobile=next_owner._sessions, grants=next_owner._grants, guard=next_guard)
                after_restart = self.service(new, app=reopened, guard=next_guard)
                self.assertIsNone(after_restart.read_completed_reply(request, expected_attempts=1))
                self.assertIsNone(after_restart.read_completed_reply(
                    replace(request, origin_binding=new.origin_binding), expected_attempts=1))
                self.assertEqual(reopened.turn_status(self.thread, request.operation_id)["assistant_message"]["text"], REPLY)
            finally:
                self.assertTrue(next_owner.stop())


if __name__ == "__main__":
    unittest.main()
