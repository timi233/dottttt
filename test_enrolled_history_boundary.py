"""Adversarial enrolled-history owner boundary; real private TLS / SQLite.

The existing handset/kernel fixtures supply certificate, listener, device
binding and store setup only. No external services, phone, production data,
inference or new wire authority. The retrospective text must stay desktop-local.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from shutil import which
import sqlite3
import ssl
import sys
from unittest import TestCase, skipUnless
from uuid import uuid4

from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER
import test_mobile_enrolled_conversation_scope as enrolled

CANARY = "仅本地原文，绝不进入旧中继传输-9C24"
OTHER = "同名另一条会话不能被带出-1D62"

HISTORY_ROUTES = (
    "/api/mobile/history/bootstrap",
    "/api/mobile/history/read",
    "/api/mobile/enrolled/history/bootstrap",
    "/api/mobile/enrolled/history/read",
    "/api/mobile/enrolled/chat/history",
    "/api/assistant",  # The ordinary local application must not be reachable here.
)


@skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and which("openssl"),
            "sealed Linux enrolled TLS evidence")
class EnrolledHistoryBoundary(TestCase):
    # Import the setup, not the test case inheritance: no unrelated tests rerun.
    setUpClass = classmethod(enrolled.EnrolledConversationKernel.setUpClass.__func__)
    setUp = enrolled.EnrolledConversationKernel.setUp
    digest = enrolled.EnrolledConversationKernel.digest
    server = enrolled.EnrolledConversationKernel.server
    approve = enrolled.EnrolledConversationKernel.approve
    native_revoke = enrolled.EnrolledConversationKernel.native_revoke
    open_listener = enrolled.EnrolledConversationKernel.open_listener
    start = enrolled.EnrolledConversationKernel.start
    client_for = enrolled.EnrolledConversationKernel.client_for
    connection = enrolled.EnrolledConversationKernel.connection
    wire = enrolled.EnrolledConversationKernel.wire
    challenge = enrolled.EnrolledConversationKernel.challenge
    approved = enrolled.EnrolledConversationKernel.approved
    candidate = enrolled.EnrolledConversationKernel.candidate
    active_rows = enrolled.EnrolledConversationKernel.active_rows
    provisional = enrolled.EnrolledConversationKernel.provisional
    assert_confirmed = enrolled.EnrolledConversationKernel.assert_confirmed
    open_scope = enrolled.EnrolledConversationKernel.open_scope
    boot = enrolled.EnrolledConversationKernel.boot
    confirm = enrolled.EnrolledConversationKernel.confirm
    select = enrolled.EnrolledConversationKernel.select
    status = enrolled.EnrolledConversationKernel.status

    def seed(self):
        self.assistant.begin_turn(self.selected["id"], str(uuid4()), CANARY, _fixed_offline=True)
        self.assistant.begin_turn(self.other["id"], str(uuid4()), OTHER, _fixed_offline=True)
        self.assistant.save_memory("Synthetic separate memory, not a thread message.")
        # Simulate another operation's arbitrary reply, not a trusted offline
        # receipt. This does not dispatch model inference.
        op = str(uuid4())
        self.assistant.begin_turn(self.selected["id"], op, "普通会话中的第二个问题")
        attempt = self.assistant.claim_turn(self.selected["id"], op)["attempt_id"]
        self.assistant.complete_turn(self.selected["id"], op, attempt, "未验证来源的合成回复")
        return self.confirm(), self.select()

    def grant(self, scope, *, duration=120):
        review = self.owner.history_review(scope)
        self.assertIsNotNone(review)
        self.assertIn(("user", CANARY), [(line.role, line.text) for line in review.messages])
        self.assertEqual(review.thread, self.selected["id"])
        self.assertNotIn(OTHER, tuple(line.text for line in review.messages))
        self.assertNotIn(("assistant","未验证来源的合成回复"),
                         [(line.role, line.text) for line in review.messages])
        self.assertIsNone(self.owner.grant_history(review, confirmed=1, duration=duration))
        grant = self.owner.grant_history(review, confirmed=True, duration=duration)
        self.assertIsNotNone(grant)
        self.assertTrue(self.owner.history_current(grant))
        return grant

    def check_routes(self, cookie):
        for route in HISTORY_ROUTES:
            with self.subTest(route=route):
                wire = self.boot(cookie, path=route, **{
                    ENROLLED_BOOTSTRAP_HEADER:None,
                    "X-Dot-Mobile-History-Bootstrap":"v1",
                    "X-Dot-Mobile-History-Proof":"a" * 64})
                self.assertEqual(wire, b"")
        path = f"/api/assistant/threads/{self.selected['id']}/history"
        self.assertEqual(self.boot(cookie, path=path), b"")
        # History actions can exist in the separately opt-in direct listener;
        # this original listener must still have none in its active route map.
        self.assertTrue(set(HISTORY_ROUTES).isdisjoint(self.listener_handle._limits))

    def test_real_registered_cookie_and_status_never_imply_history_wire_authority(self):
        cookie, scope = self.seed()
        self.status(cookie, scope)
        self.check_routes(cookie)
        grant = self.grant(scope)
        self.check_routes(cookie)
        self.status(cookie, scope)  # remains exact metadata only after grant
        self.assertTrue(self.owner.history_current(grant))
        with closing(sqlite3.connect(self.app_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_mobile_turn_origins").fetchone(), (0,))
        self.assertEqual(self.boot(cookie, cert=self.probe), b"")  # wrong leaf, same issuer
        self.assertTrue(self.owner.revoke_history(grant, confirmed=True))
        self.assertFalse(self.owner.history_current(grant))

    def test_history_grant_is_not_a_copyable_handle_and_cannot_survive_scope_aba(self):
        _, scope = self.seed()
        shown = self.owner.history_review(scope)
        self.assertIsNotNone(shown)
        self.assertIsNone(self.owner.grant_history(replace(shown), confirmed=True))
        # Open a new comparison to obtain an exact fresh owner-issued handle.
        grant = self.grant(scope)
        self.assertFalse(self.owner.history_current(replace(grant)))
        self.assertFalse(self.owner.revoke_history(replace(grant), confirmed=True))
        with ThreadPoolExecutor(max_workers=1) as wrong_native_thread:
            self.assertIsNone(wrong_native_thread.submit(self.owner.history_review, scope).result(2))
            self.assertFalse(wrong_native_thread.submit(self.owner.history_current, grant).result(2))
        self.assertIsNone(self.owner.history_review(scope))
        switched = self.select(self.other["id"])
        previous_preview = self.owner.history_review(switched)
        self.assertIsNotNone(previous_preview)
        again = self.select(self.selected["id"])
        self.assertFalse(self.owner.history_current(grant))
        self.assertIsNone(self.owner.grant_history(previous_preview, confirmed=True))
        self.assertIsNone(self.owner.history_review(scope))
        latest = self.grant(again)
        self.assertFalse(self.owner.revoke_history(grant, confirmed=True))
        self.assertTrue(self.owner.history_current(latest))

    def test_expired_grant_is_never_resurrected_by_clock_or_scope_reuse(self):
        _, scope = self.seed()
        grant = self.grant(scope, duration=2)
        self.assertGreater(grant.expires, self.wall[0])
        deadline = grant.expires
        self.wall[0] = deadline - 1
        self.assertTrue(self.owner.history_current(grant))
        self.wall[0] = deadline
        self.assertFalse(self.owner.history_current(grant))
        self.wall[0] = deadline - 1   # the durable owner clock floor must not reanimate it
        self.assertFalse(self.owner.history_current(grant))

    def test_independent_certificate_revocation_invalidates_native_history(self):
        cookie, scope = self.seed()
        grant = self.grant(scope)
        self.assertTrue(self.native_revoke("phone"))
        self.assertFalse(self.owner.history_current(grant))
        self.assertIsNone(self.owner.history_review(scope))
        self.assertEqual(self.boot(cookie), b"")
        self.check_routes(cookie)


    def test_source_edit_does_not_reuse_stale_preview_or_grant(self):
        _, scope = self.seed()
        old = self.owner.history_review(scope)
        self.assertIsNotNone(old)
        with closing(sqlite3.connect(self.app_path, isolation_level=None)) as writer:
            self.assertEqual(writer.execute(
                "UPDATE assistant_messages SET text=? WHERE thread_id=? AND text=?",
                ("已改变的另一版合成原文", self.selected["id"], CANARY)).rowcount, 1)
        self.assertIsNone(self.owner.grant_history(old, confirmed=True))
        fresh = self.owner.history_review(scope)
        self.assertIsNotNone(fresh)
        self.assertIn(("user","已改变的另一版合成原文"),
                      [(line.role, line.text) for line in fresh.messages])
        grant = self.owner.grant_history(fresh, confirmed=True)
        self.assertIsNotNone(grant)
        self.assertTrue(self.owner.history_current(grant))
        with closing(sqlite3.connect(self.app_path, isolation_level=None)) as writer:
            self.assertEqual(writer.execute(
                "UPDATE assistant_messages SET text=? WHERE thread_id=? AND text=?",
                (CANARY, self.selected["id"], "已改变的另一版合成原文")).rowcount, 1)
        self.assertFalse(self.owner.history_current(grant))
        with closing(sqlite3.connect(self.app_path, isolation_level=None)) as writer:
            self.assertEqual(writer.execute(
                "UPDATE assistant_messages SET text=? WHERE thread_id=? AND text=?",
                ("已改变的另一版合成原文", self.selected["id"], CANARY)).rowcount, 1)
        self.assertFalse(self.owner.history_current(grant))  # An observed edit cannot revive it.

    def test_preview_only_and_dismissal_never_produce_a_grantable_handle(self):
        _, scope = self.seed()
        owner = self.owner
        armed = owner.history_review(scope)
        preview = owner.history_review(scope, preview_only=True)
        self.assertIsNotNone(preview)
        self.assertEqual(preview.messages, armed.messages)
        self.assertIsNone(owner.grant_history(armed, confirmed=True))
        self.assertIsNone(owner.grant_history(preview, confirmed=True))
        fresh = owner.history_review(scope)
        self.assertIsNotNone(fresh)
        self.assertTrue(owner.dismiss_history_review(fresh))
        self.assertFalse(owner.dismiss_history_review(fresh))
        self.assertIsNone(owner.grant_history(fresh, confirmed=True))

if __name__ == "__main__":
    from unittest import main
    main()
