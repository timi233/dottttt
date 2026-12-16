"""Local approval identity, immutable content and scope, and revocation."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_native_operation_authority import open_native_operation_authority
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_owner import DesktopOutboundPeer


class OperatorAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.now = 70
        self.scope = dict(deployment="test", desktop="desk", workspace="work", device="phone",
                          session="browser", thread_id=uuid4().hex, generation=uuid4().hex)
        self.operation = str(uuid4())
        self.prompt = "多行合成内容\nCafe\u0301 🎵 "
        self.op = open_native_operation_authority(enabled=True, clock=lambda: self.now)
        self.args = dict(scope=self.scope, operation_id=self.operation, prompt=self.prompt)
        self.rights = dict(confirmed=True, allow_send=True, allow_original_reply=True)
        self.route = _ApprovedRoute(
            DesktopOutboundPeer(self.scope["deployment"], self.scope["desktop"],
                                self.scope["device"], self.scope["session"]),
            self.scope["workspace"], self.scope["thread_id"], self.scope["generation"], 200,
        )
        for name in ("socket.socket", "socket.getaddrinfo"):
            self.enterContext(patch(name, side_effect=AssertionError("operator must stay offline")))

    def confirmed(self):
        review = self.op.propose(**self.args)
        self.assertIsNotNone(review)
        grant = self.op.confirm(review, **self.rights)
        self.assertIsNotNone(grant)
        return review, grant

    def test_inert_and_invalid_proposal(self):
        self.assertIsNone(open_native_operation_authority())
        self.assertIsNone(open_native_operation_authority(enabled=1))
        for patch_fields in (dict(scope=None), dict(scope={**self.scope, "allow_send": True}),
                             dict(scope={**self.scope, "thread_id": "unknown"}),
                             dict(operation_id="unknown"), dict(prompt=" "), dict(prompt="a\0z"),
                             dict(prompt="a" * 100_000), dict(prompt="a\udcffz")):
            self.assertIsNone(self.op.propose(**{**self.args, **patch_fields}))

    def test_exact_review_object_and_full_prompt_without_mutable_alias(self):
        review = self.op.propose(**self.args)
        altered = replace(review, prompt=review.prompt.strip())
        self.assertTrue(self.op.pending(review))
        self.assertFalse(self.op.pending(altered))
        self.assertFalse(self.op.pending(replace(review)))
        self.assertIsNone(self.op.confirm(altered, **self.rights))
        self.assertIsNone(self.op.confirm(replace(review), **self.rights))
        self.scope["workspace"] = "different"
        self.assertEqual(review.scope["workspace"], "work")
        with self.assertRaises(TypeError):
            review.scope["desktop"] = "different"
        self.assertEqual(review.prompt, self.prompt)
        self.assertNotIn(self.prompt, repr(review))
        grant = self.op.confirm(review, **self.rights)
        self.assertIsNotNone(grant)
        self.assertFalse(self.op.pending(review))
        self.assertIsNone(self.op.confirm(review, **self.rights))
        self.assertFalse(grant.matches_scope(self.scope))
        self.assertTrue(grant.matches_scope(dict(review.scope)))

    def test_both_rights_and_exact_boolean_confirmation_are_required(self):
        options = ({}, {"confirmed": True}, {**self.rights, "confirmed": 1},
                   {**self.rights, "allow_send": 1}, {**self.rights, "allow_original_reply": False})
        for flags in options:
            with self.subTest(flags=flags):
                op = open_native_operation_authority(enabled=True, clock=lambda: self.now)
                review = op.propose(**self.args)
                self.assertIsNone(op.confirm(review, **flags))
                self.assertIsNone(op.confirm(review, **self.rights))
                self.assertIsNone(op.propose(**self.args))

    def test_callbacks_see_exact_operation_original_bytes_and_scope(self):
        _, grant = self.confirmed()
        self.assertTrue(grant.verify_delivery(self.route, self.operation, self.prompt))
        for field in self.scope:
            self.assertIsNone(grant.coordinator_authorizer({**self.scope, field: "different"}))
        self.assertIsNone(grant.coordinator_authorizer(...))
        callback = grant.coordinator_authorizer(self.scope)
        self.assertTrue(callback(self.operation, self.prompt))
        self.assertFalse(callback(self.operation, self.prompt.strip()))
        self.assertFalse(callback(self.operation, self.prompt.replace("e\u0301", "é")))
        self.assertFalse(callback(str(uuid4()), self.prompt))
        self.assertFalse(callback(..., ...))
        self.assertFalse(grant.verify_delivery(self.route, ..., ...))
        self.assertFalse(grant.verify_delivery(replace(self.route, expires=...), self.operation, self.prompt))
        self.assertIsNone(grant.desktop_verifier(replace(self.route, generation=uuid4().hex)))
        self.assertIsNone(grant.desktop_verifier(replace(self.route, expires=self.now)))
        exact = grant.desktop_verifier(self.route)
        self.assertIsNotNone(exact)
        self.assertTrue(exact(self.route, self.operation, self.prompt))
        self.assertFalse(exact(replace(self.route), self.operation, self.prompt))
        self.assertFalse(exact(vars(self), self.operation, self.prompt))
        # A lookalike grant instance carries no authority, even inside this test.
        self.assertFalse(replace(grant).authorize(self.operation, self.prompt))

    def test_clock_expiry_rollback_and_errors_retire_not_extend(self):
        review, grant = self.confirmed()
        self.assertLessEqual(grant.expires, review.expires)
        self.now = grant.expires - .001
        self.assertTrue(grant.authorize(self.operation, self.prompt))
        self.now = grant.expires
        self.assertFalse(grant.authorize(self.operation, self.prompt))
        self.now = 70
        self.assertFalse(grant.authorize(self.operation, self.prompt))
        self.assertIsNone(self.op.propose(**self.args))
        for bad in (True, -1, float("nan"), float("inf"), 69):
            op = open_native_operation_authority(enabled=True, clock=lambda: self.now)
            review = op.propose(**self.args)
            self.now = bad
            self.assertIsNone(op.confirm(review, **self.rights))
            self.now = 70
            self.assertIsNone(op.confirm(review, **self.rights))

    def test_confirmation_at_exact_expiry_is_denied(self):
        review = self.op.propose(**self.args)
        self.now = review.expires
        self.assertFalse(self.op.pending(review))
        self.assertIsNone(self.op.confirm(review, **self.rights))
        self.assertIsNone(self.op.propose(**self.args))

    def test_concurrent_duplicate_confirm_one_grant_and_revoke_drains(self):
        review = self.op.propose(**self.args)
        started = Event()

        def revoke():
            started.set()
            self.op.revoke()

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.op.confirm(review, **self.rights), range(8)))
            grant, = [g for g in results if g is not None]
            with grant.activity() as active:
                self.assertIs(active, True)
                self.assertTrue(grant.authorize(self.operation, self.prompt))
                pending = pool.submit(revoke)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    pending.result(.04)
            pending.result(2)
        with grant.activity() as active:
            self.assertIs(active, False)
        self.assertFalse(grant.authorize(self.operation, self.prompt))
        self.assertIsNone(self.op.propose(**self.args))

    def test_real_mailbox_does_not_retain_ready_or_unread_reply_after_revoke(self):
        _, grant = self.confirmed()
        desktop, phone = object(), object()
        persisted = open_coordinator_mailbox(
            enabled=True, scope=self.scope, desktop=desktop, phone=phone,
            expires=grant.expires, clock=lambda: self.now,
            authorize=grant.coordinator_authorizer(self.scope))
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted.submit(phone, self.operation, self.prompt), "waiting")
        attrs = {"scope": self.scope, "operation_id": self.operation}
        self.assertEqual(persisted.desktop_exchange(desktop, "poll", {"scope": self.scope})["prompt"],
                         self.prompt)
        self.assertEqual(persisted.desktop_exchange(desktop, "ready", attrs)["state"], "ready")
        self.assertEqual(persisted.desktop_exchange(desktop, "publish", {**attrs, "reply": "合成回复"})["state"],
                         "accepted")
        self.op.revoke()
        self.assertIsNone(persisted.read(phone, self.operation))
        self.assertIsNone(persisted.status(phone, self.operation))
        self.assertFalse(persisted.acknowledge(phone, self.operation))
