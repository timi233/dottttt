"""Actual synthetic TLS request identity and two-phase one-use fences."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import patch

import mobile_enrolled_phone_identity as identity
import mobile_enrolled_phone_request as req
import test_mobile_enrolled_phone_identity as handset_fixture


class RequestDefaultTests(unittest.TestCase):
    def test_only_explicit_native_verifier_enables_request_gate(self):
        self.assertIsNone(req.open_enrolled_phone_request_gate())
        self.assertIsNone(req.open_enrolled_phone_request_gate(enabled=True, verifier={"trusted": True}))
        self.assertIsNone(req.open_enrolled_phone_request_gate(enabled=1, verifier=object()))


class RealRequestTests(handset_fixture.MemoryTLSHandset):
    def setUp(self):
        super().setUp()
        self.request_gate = req.open_enrolled_phone_request_gate(enabled=True, verifier=self.verifier)
        self.assertIsNotNone(self.request_gate)
        self.addCleanup(self.request_gate.close)

    def ticket(self, *, connection=None, action=req.PhoneRequestAction.REPLY, **changes):
        if connection is None:
            connection = self.peers()[1]
        args = {"action": action, "deadline": monotonic() + 3, **changes}
        proof = self.request_gate.capture_request(connection, **args)
        return proof, connection

    def take(self, proof, captured_connection, *, phase=req.PhoneRequestPhase.MUTATION, guard=None, **changes):
        spec = dict(connection=captured_connection, phase=phase, action=proof.action, principal=proof.principal,
                    durable_guard=guard if guard is not None else self.guard)
        return self.request_gate.take_request(proof, **{**spec, **changes})

    @contextmanager
    def guard(self, witness):
        # Scope for this test only: hold the real handset registry. No fake
        # desktop or paired-browser join, and no actual publication.
        self.assertTrue(witness.live_for(self.verifier))
        with closing(identity._connect(witness.directory)) as db:
            yield identity._active(db, witness.pin) == witness.epoch and witness.live_for(self.verifier)

    def test_ticket_exact_sequential_takes_and_witness_has_no_standalone_authority(self):
        ticket, connection = self.ticket()
        self.assertIs(type(ticket), req.EnrolledPhoneRequestProof)
        witnesses = []

        @contextmanager
        def capture(witness):
            witnesses.append(witness)
            self.assertTrue(witness.live_for(self.verifier))
            self.assertFalse(witness.live_for(self.open()))
            self.assertFalse(replace(witness).live_for(self.verifier))
            with ThreadPoolExecutor(1) as worker:
                self.assertFalse(worker.submit(witness.live_for, self.verifier).result(1))
            with self.guard(witness) as allowed:
                yield allowed

        with self.take(ticket, connection, guard=capture) as verified:
            self.assertIs(verified, ticket.principal)
            self.assertTrue(witnesses[-1].live_for(self.verifier))
        self.assertFalse(witnesses[-1].live_for(self.verifier))
        with self.take(ticket, connection, guard=capture, phase=req.PhoneRequestPhase.FINALIZATION) as verified:
            self.assertIs(verified, ticket.principal)
            self.assertTrue(witnesses[-1].live_for(self.verifier))
        self.assertFalse(witnesses[-1].live_for(self.verifier))
        self.assertFalse(witnesses[0].live_for(self.verifier))
        self.assertIsNot(witnesses[0], witnesses[1])
        self.assertIsNone(self.ticket(connection=connection)[0])
        with self.take(ticket, connection, phase=req.PhoneRequestPhase.FINALIZATION) as verified:
            self.assertIsNone(verified)

    def test_wrong_socket_route_principal_and_out_of_order_phase_consume(self):
        for changed in (dict(connection=self.peers()[1]),
                        dict(action=req.PhoneRequestAction.SEND),
                        dict(action=req.PhoneRequestAction.REPLY.value),
                        dict(phase=req.PhoneRequestPhase.FINALIZATION)):
            ticket, conn = self.ticket()
            with self.take(ticket, conn, **changed) as verified:
                self.assertIsNone(verified)
            with self.take(ticket, conn) as verified:
                self.assertIsNone(verified)
        ticket, conn = self.ticket()
        with self.take(ticket, conn, principal=replace(ticket.principal)) as verified:
            self.assertIsNone(verified)
        with self.take(ticket, conn) as verified:
            self.assertIsNone(verified)

    def test_malformed_capture_is_not_recaptured_and_new_tls_needs_same_exact_principal(self):
        for change in (dict(action=req.PhoneRequestAction.REPLY.value), dict(deadline=monotonic() + 30)):
            sock = self.peers()[1]
            self.assertIsNone(self.ticket(connection=sock, **change)[0])
            self.assertIsNone(self.ticket(connection=sock)[0])
        first, conn = self.ticket()
        second, _ = self.ticket(same_principal=first.principal)
        self.assertIs(second.principal, first.principal)
        third, other = self.ticket(same_principal=replace(first.principal))
        self.assertIsNone(third)
        self.assertIsNone(self.ticket(connection=other)[0])
        copied = replace(first)
        with self.take(copied, conn) as verified:
            self.assertIsNone(verified)
        with self.take(first, conn) as verified:
            self.assertIs(verified, first.principal)

    def test_expiry_clock_rollback_wrong_process_and_tls_drift_deny(self):
        t, conn = self.ticket()
        with patch("mobile_enrolled_phone_request.os.getpid", return_value=self.request_gate._pid + 1):
            with self.take(t, conn) as handle:
                self.assertIsNone(handle)
        with patch("mobile_enrolled_phone_request.monotonic", return_value=t.deadline):
            with self.take(t, conn) as handle:
                self.assertIsNone(handle)
        t, conn = self.ticket()
        with patch("mobile_enrolled_phone_request.monotonic", return_value=t.deadline - 5):
            with self.take(t, conn) as handle:
                self.assertIsNone(handle)
        t, conn = self.ticket()
        self.tls.num_tickets = 1
        with self.take(t, conn) as handle:
            self.assertIsNone(handle)

    def test_required_durable_guard_bool_and_failed_take_never_arm_finalization(self):
        for invalid in (None, 1, {}, object()):
            t, conn = self.ticket()
            with self.take(t, conn, durable_guard=invalid) as handle:
                self.assertIsNone(handle)
            with self.take(t, conn, phase=req.PhoneRequestPhase.FINALIZATION) as handle:
                self.assertIsNone(handle)
        t, conn = self.ticket()
        with self.take(t, conn, guard=lambda _: nullcontext(1)) as handle:
            self.assertIsNone(handle)
        with self.take(t, conn, phase=req.PhoneRequestPhase.FINALIZATION) as handle:
            self.assertIsNone(handle)
        t, conn = self.ticket()
        with self.assertRaisesRegex(ValueError, "fixture"):
            with self.take(t, conn) as handle:
                self.assertIs(handle, t.principal)
                raise ValueError("fixture")
        with self.take(t, conn, phase=req.PhoneRequestPhase.FINALIZATION) as handle:
            self.assertIsNone(handle)

    def test_independent_database_revocation_between_takes_refuses_final(self):
        t, conn = self.ticket()
        with self.take(t, conn) as handle:
            self.assertIs(handle, t.principal)
        script = """import sys
from mobile_enrolled_phone_identity import EnrolledPhonePin, revoke_phone_certificate
assert revoke_phone_certificate(directory=sys.argv[1], expected=EnrolledPhonePin(*sys.argv[2:]), confirmed=True)
"""
        pin = self.pin
        subprocess.run([sys.executable, "-BS", "-c", script, str(self.directory), pin.deployment, pin.desktop,
                        pin.workspace, pin.handset, pin.origin, pin.client_sha256, pin.issuer_sha256],
                       check=True, timeout=6, cwd=req.__file__.rsplit("/", 1)[0], stdin=subprocess.DEVNULL)
        with self.take(t, conn, phase=req.PhoneRequestPhase.FINALIZATION) as handle:
            self.assertIsNone(handle)
        self.assertIsNone(self.ticket()[0])

    def test_local_close_drops_all_captured_requests_not_durable_phone_id(self):
        t, conn = self.ticket()
        self.request_gate.close()
        with self.take(t, conn) as handle:
            self.assertIsNone(handle)
        self.assertIsNone(self.ticket()[0])
        # Closing this request gate does not durably revoke the independent
        # handset registration. The owner must take the explicit revoke path.
        self.assertIsNotNone(self.open())


def load_tests(loader, _, __):
    return unittest.TestSuite([loader.loadTestsFromTestCase(RequestDefaultTests), *(
        RealRequestTests(name) for name in (
            "test_ticket_exact_sequential_takes_and_witness_has_no_standalone_authority",
            "test_wrong_socket_route_principal_and_out_of_order_phase_consume",
            "test_malformed_capture_is_not_recaptured_and_new_tls_needs_same_exact_principal",
            "test_expiry_clock_rollback_wrong_process_and_tls_drift_deny",
            "test_required_durable_guard_bool_and_failed_take_never_arm_finalization",
            "test_independent_database_revocation_between_takes_refuses_final",
            "test_local_close_drops_all_captured_requests_not_durable_phone_id",
        )
    )])
