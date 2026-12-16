"""Exact staged proposal through the real paired HTTPS browser adapter."""
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_native_operation_authority import open_native_operation_authority
from mobile_operator_review_cli import review_operation
import test_mobile_coordinator_service as service_fixture


class Console:
    """Captured synthetic console choice; use the actual native review path."""
    def __init__(self, choice):
        self.choice, self.lines = choice, []

    def usable(self):
        return True

    def write(self, line):
        self.lines.append(line)

    def read(self):
        return self.choice


class RealProposal(service_fixture.RealLoopbackCoordinator):
    def setup_proposal(self):
        self.operator = open_native_operation_authority(enabled=True)
        self.clock = [100.]

        def mount(**opts):
            self.gate = open_quarantined_operations(
                enabled=True, resolve=opts["resolve"], operator=self.operator, clock=lambda: self.clock[0])
            return open_coordinator_phone_adapter(**{**opts, "resolve": self.gate.resolve})

        with patch.object(service_fixture, "open_coordinator_phone_adapter", side_effect=mount):
            post, cookie = self.pair_phone()
        self.stage_scope = self.stage(derive_authorize=self.gate.derive_authorize)
        self.assertIsNotNone(self.stage_scope)
        self.assertEqual(post(BOOTSTRAP_ROUTE, {}, cookie=cookie)[0], 403)
        self.assertIsNone(self.gate.take_review())
        self.assertTrue(self.stage_scope.activate(self.route))
        self.transport._verify = self.gate.verify_delivery  # Exact native verifier, never wire allow flags.
        self.assertIsNone(self.transport.poll_verified(self.route))
        status, boot, _ = post(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertEqual(status, 200)
        selection = {"thread_id": self.thread, "operation_id": self.op}

        def submit(**change):
            return post(SEND_ROUTE, {**selection, "prompt": self.prompt, **change},
                        cookie=cookie, proof=boot["send_csrf"])

        def status(**change):
            return post(REPLY_ROUTE, {**selection, **change},
                        cookie=cookie, proof=boot["reply_csrf"])

        return submit, status

    def test_proposal_exactly_one_no_delivery_until_independent_native_review(self):
        submit, status = self.setup_proposal()
        self.assertEqual(submit()[:2], (200, {"state": "pending_review"}))
        self.assertEqual(submit()[:2], (200, {"state": "pending_review"}))
        self.assertEqual(submit(prompt="different")[0], 403)
        self.assertEqual(submit(operation_id=str(uuid4()))[:2], (200, {"state": "busy"}))
        self.assertEqual(status()[:2], (200, {"state": "pending_review"}))
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.assertFalse(self.gate.verify_delivery(self.route, self.op, self.prompt))
        self.assertEqual(self.service._box.status(self.service._ref, self.op), None)

        review = self.gate.take_review()
        self.assertIs(review, self.gate.take_review())
        self.assertEqual((review.operation_id, review.prompt), (self.op, self.prompt))

        outsider = open_native_operation_authority(enabled=True)
        forgery = outsider.propose(scope=dict(review.scope), operation_id=review.operation_id, prompt=review.prompt)
        false_grant = review_operation(outsider, forgery, _terminal=Console("APPROVE"))
        self.assertFalse(self.gate.admit(review, false_grant))
        self.assertIsNone(self.transport.poll_verified(self.route))

        terminal = Console("APPROVE")
        grant = review_operation(self.operator, review, _terminal=terminal)
        self.assertTrue(any(self.prompt in line for line in terminal.lines))
        self.assertTrue(self.gate.admit(review, grant))
        self.assertFalse(self.gate.admit(review, grant))
        delivery = self.transport.poll_verified(self.route)
        self.assertEqual((delivery.operation_id, delivery.prompt), (self.op, self.prompt))
        self.assertTrue(self.transport.publish(self.route, self.op, lambda *_: self.answer))
        self.assertEqual(status()[:2], (200, {"text": self.answer}))
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.assertEqual(submit()[:2], (200, {"state": "reply"}))
        self.assertEqual(submit(prompt="changed replay")[0], 403)
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.gate.revoke()
        self.assertEqual(status()[0], 403)

    def test_proposal_decline_clears_raw_text_and_cannot_rearm(self):
        submit, status = self.setup_proposal()
        self.assertEqual(submit()[0], 200)
        review = self.gate.take_review()
        self.assertIsNone(review_operation(self.operator, review, _terminal=Console("")))
        self.assertTrue(self.gate.decline(review, confirmed=True))
        self.assertIsNone(self.gate._draft)
        self.assertIsNone(self.gate._review)
        self.assertEqual(status()[:2], (200, {"state": "declined"}))
        self.assertEqual(submit()[0], 403)
        self.assertEqual(submit(operation_id=str(uuid4()))[0], 403)
        self.assertIsNone(self.gate.take_review())
        self.assertIsNone(self.transport.poll_verified(self.route))

    def test_proposal_expiry_clears_unattended_without_enqueuing(self):
        submit, status = self.setup_proposal()
        self.assertEqual(submit()[0], 200)
        self.clock[0] += 44
        self.assertEqual(submit()[:2], (200, {"state": "pending_review"}))
        self.clock[0] += 1
        self.gate.tick()
        self.assertIsNone(self.gate._draft)
        self.assertEqual(status()[:2], (200, {"state": "expired"}))
        self.assertEqual(submit()[0], 403)
        self.assertIsNone(self.gate.take_review())
        self.assertIsNone(self.transport.poll_verified(self.route))

    def test_proposal_idle_timer_clears_without_a_second_phone_request(self):
        submit, status = self.setup_proposal()
        cleared = Event()
        finish = self.gate._finish

        def note(state):
            finish(state)
            if state == "expired":
                cleared.set()

        with patch("mobile_coordinator_proposals._REVIEW_SECONDS", .4), patch.object(
                self.gate, "_finish", side_effect=note):
            self.assertEqual(submit()[:2], (200, {"state": "pending_review"}))
            self.clock[0] += .5
            self.assertTrue(cleared.wait(2))
        self.assertIsNone(self.gate._draft)
        self.assertEqual(status()[:2], (200, {"state": "expired"}))
        self.assertIsNone(self.transport.poll_verified(self.route))

    def test_proposal_pinned_scope_cancel_prevents_late_native_grant(self):
        submit, status = self.setup_proposal()
        self.assertEqual(submit()[0], 200)
        review = self.gate.take_review()
        grant = review_operation(self.operator, review, _terminal=Console("APPROVE"))
        self.stage_scope.cancel()
        self.assertFalse(self.gate.admit(review, grant))
        self.assertIsNone(self.gate._draft)
        self.assertEqual(status()[0], 403)


def load_tests(loader, _, __):
    return unittest.TestSuite(RealProposal(name) for name in loader.getTestCaseNames(RealProposal)
                              if name.startswith("test_proposal_"))
