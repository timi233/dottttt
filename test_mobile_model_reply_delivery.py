"""Evidence for the existing local mobile reply boundary; not a delivery route."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import sqlite3
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore, TURN_LEASE, TURN_TTL
from mobile_grants import MobileGrantStore
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore

MOMENT = datetime(2031, 1, 1, tzinfo=timezone.utc)
PROMPT = "Synthetic question, never export from acknowledgement"
REPLY = "Synthetic completed reply, desk-local for now"


class CurrentReplyBoundaryTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.app = AssistantStore(str(folder / "app.sqlite"))
        self.addCleanup(self.app.close)
        self.now = int(MOMENT.timestamp())
        self.mobile = MobileSessionStore(folder / "mobile.sqlite", "reply-evidence", now=lambda: self.now)
        self.grants = MobileGrantStore(self.mobile)
        self.endpoint = TrustedMobileEndpoint("https://127.0.0.1:4443")
        self.guard = MobileModelLiveConsent(self.grants, endpoint=self.endpoint,
                                           binding_key=bytes(range(32)), enabled=True)
        self.thread = self.app.new_thread("Synthetic thread")["id"]

    def paired_authority(self):
        invitation = self.mobile.claim_invite(self.mobile.new_invite())
        self.assertTrue(self.mobile.approve_pair(self.mobile.pending_pair().pair_id,
                                                invitation.comparison_code))
        device = self.mobile.redeem_claim(invitation.claim_secret)
        self.assertTrue(self.grants.replace(device.device_id, thread_ids=frozenset({self.thread})))
        decision = self.guard.grant_send(device.device_id, self.thread, confirmed=True)
        with self.guard.submission(received_on=self.endpoint, origin=self.endpoint.origin,
              session_secret=device.session_secret, csrf_secret=device.csrf_secret,
              thread_id=self.thread, consent_reference=decision.reference) as authority:
            self.assertIsNotNone(authority)
        return device, authority

    def start(self, authority):
        op = str(uuid4())
        with self.guard.revalidate(authority) as live:
            self.assertIs(live, authority)
            self.assertEqual(self.app.begin_mobile_model_turn(self.thread, op, PROMPT,
                now=MOMENT, origin_binding=live.origin_binding)["state"], "pending")
            claim = self.app.claim_mobile_model_turn(self.thread, op, expected_attempts=0,
                now=MOMENT, origin_binding=live.origin_binding)
        return op, claim["attempt_id"]

    def guarded_reply(self, authority, op, attempt, *, thread=None, now=MOMENT):
        with self.guard.revalidate(authority) as live:
            if live is None:
                return None
            return self.app.read_completed_mobile_model_reply(
                self.thread if thread is None else thread, op, attempt,
                origin_binding=live.origin_binding, now=now)

    def finish(self, authority, op, attempt, *, now=MOMENT):
        with self.guard.revalidate(authority) as live:
            self.assertIs(live, authority)
            return self.app.complete_mobile_model_turn(self.thread, op, attempt, REPLY,
                                                       now=now, origin_binding=live.origin_binding)

    def test_authorized_returns_only_one_reply_without_using_desktop_or_writing(self):
        _, authority = self.paired_authority()
        other = self.app.new_thread("Synthetic independent conversation")["id"]
        op, attempt = self.start(authority)
        self.assertIsNone(self.guarded_reply(authority, op, attempt))
        self.assertEqual(self.finish(authority, op, attempt)["state"], "complete")
        self.app.append(other, "user", "Other thread does not invalidate original")
        seen = set()
        allowed = {"assistant_turn_operations", "assistant_mobile_turn_origins", "assistant_messages"}
        def inspect(action, table, *_):
            if action == sqlite3.SQLITE_READ:
                seen.add(table)
                return sqlite3.SQLITE_OK if table in allowed else sqlite3.SQLITE_DENY
            if action not in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.app._db.set_authorizer(inspect)
        try:
            with patch.object(self.app, "turn_status", side_effect=AssertionError("desktop accessor used")):
                received = self.guarded_reply(authority, op, attempt)
                self.assertEqual(received, REPLY)
                self.assertEqual(self.guarded_reply(authority, op, attempt), REPLY)
        finally:
            self.app._db.set_authorizer(None)
        self.assertEqual(seen, allowed)

    def test_wrong_attempt_thread_operation_ttl_and_supersession_fail_closed(self):
        _, authority = self.paired_authority()
        op, attempt = self.start(authority)
        self.finish(authority, op, attempt)
        other = self.app.new_thread("Synthetic alternate conversation")["id"]
        for wrong_op, wrong_attempt, wrong_thread in (
                (op, "x" * 43, self.thread), (str(uuid4()), attempt, self.thread),
                (op, attempt, other), (op, attempt, " " + self.thread)):
            self.assertIsNone(self.guarded_reply(authority, wrong_op, wrong_attempt, thread=wrong_thread))
        self.assertIsNone(self.guarded_reply(authority, op, attempt, now=MOMENT + TURN_TTL))
        self.app.append(self.thread, "user", "A newer message supersedes delivery of this receipt")
        self.assertIsNone(self.guarded_reply(authority, op, attempt))
        self.assertEqual(self.app.turn_status(self.thread, op, now=MOMENT)["assistant_message"]["text"], REPLY)

    def test_malformed_saved_reply_is_never_read_as_a_different_role_or_thread(self):
        _, authority = self.paired_authority()
        op, attempt = self.start(authority)
        self.finish(authority, op, attempt)
        other = self.app.new_thread("Synthetic corrupt-target fixture")["id"]
        other_message = self.app.append(other, "assistant", "Other thread's private result")
        with self.app._tx(True):
            self.app._db.execute("UPDATE assistant_turn_operations SET assistant_message_id=? WHERE id=?",
                                 (other_message["id"], op))
        self.assertIsNone(self.guarded_reply(authority, op, attempt))

    def test_complete_public_ack_has_neither_text_nor_attempt_id(self):
        _, authority = self.paired_authority()
        op, attempt_id = self.start(authority)
        with self.guard.revalidate(authority) as live:
            ack = self.app.complete_mobile_model_turn(self.thread, op, attempt_id, REPLY,
                      now=MOMENT, origin_binding=live.origin_binding)
            self.assertEqual(ack, {"state": "complete", "attempts": 1, "retryable": False})
            self.assertEqual(self.app.mobile_model_turn_ack(self.thread, op, now=MOMENT,
                                   origin_binding=live.origin_binding), ack)
        # This compatibility surface is for the local desktop only.
        desktop = self.app.turn_status(self.thread, op, now=MOMENT)
        self.assertEqual(desktop["user_message"]["text"], PROMPT)
        self.assertEqual(desktop["assistant_message"]["text"], REPLY)
        self.assertNotIn("attempt_id", desktop)

    def test_same_thread_other_device_and_revoked_device_cannot_use_own_authority(self):
        device, a = self.paired_authority()
        _, b = self.paired_authority()
        op, attempt = self.start(a)
        with self.guard.revalidate(a) as live:
            self.assertEqual(self.app.complete_mobile_model_turn(self.thread, op, attempt, REPLY,
                  now=MOMENT, origin_binding=live.origin_binding)["state"], "complete")
        with self.guard.revalidate(b) as live:
            self.assertIsNotNone(live)
            with self.assertRaisesRegex(ValueError, "mobile turn access denied"):
                self.app.mobile_model_turn_ack(self.thread, op, now=MOMENT,
                                              origin_binding=live.origin_binding)
        self.assertIsNone(self.guarded_reply(b, op, attempt))
        self.assertEqual(self.guarded_reply(a, op, attempt), REPLY)
        self.assertTrue(self.guard.revoke_send(device.device_id, self.thread))
        self.assertIsNone(self.guard.probe(a))
        self.assertIsNone(self.guarded_reply(a, op, attempt))
        # Revoking phone delivery does not delete the desktop owner's history.
        self.assertEqual(self.app.turn_status(self.thread, op, now=MOMENT)["assistant_message"]["text"], REPLY)

    def test_attempt_count_receipt_is_not_the_original_worker_token(self):
        _, authority = self.paired_authority()
        op, old_attempt = self.start(authority)
        later = MOMENT + TURN_LEASE
        # Desktop recovery must not use a stale first-attempt token to publish.
        with self.guard.revalidate(authority) as live:
            claim = self.app.claim_mobile_model_turn(self.thread, op, expected_attempts=1,
                    now=later, origin_binding=live.origin_binding)
            fresh = claim["attempt_id"]
            self.assertIsNotNone(fresh)
            self.assertNotEqual(fresh, old_attempt)
            with self.assertRaisesRegex(ValueError, "mobile turn access denied"):
                self.app.complete_mobile_model_turn(self.thread, op, old_attempt,
                      "Synthetic stale reply", now=later, origin_binding=live.origin_binding)
            ack = self.app.complete_mobile_model_turn(self.thread, op, fresh, REPLY,
                      now=later, origin_binding=live.origin_binding)
            self.assertEqual(ack, {"state": "complete", "attempts": 2, "retryable": False})
            self.assertNotIn("attempt_id", ack)
        self.assertIsNone(self.guarded_reply(authority, op, old_attempt, now=later))
        self.assertEqual(self.guarded_reply(authority, op, fresh, now=later), REPLY)


if __name__ == "__main__":
    unittest.main()
