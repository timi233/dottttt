"""Exact native projection and desktop store/egress fencing, no real data."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from dataclasses import fields, replace
import ssl
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_desktop_operation_permit import DesktopOperationPermit, install_desktop_operation_permit
from mobile_local_stage_ipc import LocalDesktopStage, _labels
from mobile_native_operation_authority import open_native_operation_authority
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_https import _scope
from mobile_outbound_owner import DesktopOutboundPeer, _StoreRetirement, open_desktop_outbound_owner
import test_mobile_outbound_owner as owner_fixture
import test_mobile_coordinator_service as relay_fixture


_ORIGIN = "https://coordinator.invalid:8443"
_TEXT = "多行 合成正文\nCafe\u0301"

def _grant(route, op, prompt):
    operator = open_native_operation_authority(enabled=True)
    scope = _scope(route)
    review = operator.propose(scope=scope, operation_id=op, prompt=prompt)
    grant = operator.confirm(review, confirmed=True, allow_send=True, allow_original_reply=True)
    return operator, review, grant


class ExactDesktopPermit(unittest.TestCase):
    def setUp(self):
        self.route = _ApprovedRoute(DesktopOutboundPeer("dep", "desk", "phone", "session"),
                                    "workspace", uuid4().hex, uuid4().hex, monotonic() + 60)
        self.op = str(uuid4())
        self.operator, self.review, self.grant = _grant(self.route, self.op, _TEXT)
        self.scope = _scope(self.route)
        self.enterContext(patch("socket.socket", side_effect=AssertionError("pure local permit used network")))

    def project(self):
        return self.grant.export_exact_operation(self.review, self.scope, origin=_ORIGIN)

    def test_exact_native_review_exports_once_without_plaintext(self):
        self.assertIsNone(self.grant.export_exact_operation(replace(self.review), self.scope, origin=_ORIGIN))
        self.assertIsNone(self.grant.export_exact_operation(self.review, self.scope, origin="https://a.invalid"))
        other_scope = {**self.scope, "thread_id": uuid4().hex}
        self.assertIsNone(self.grant.export_exact_operation(self.review, other_scope, origin=_ORIGIN))
        self.assertIsNone(self.grant.export_exact_operation(
            self.review, self.scope, origin=_ORIGIN, expires=self.grant.expires + 1))
        p = self.project()
        self.assertIsNotNone(p)
        self.assertTrue(self.grant.projection_current(p))
        self.assertFalse(self.grant.projection_current(replace(p)))
        self.assertEqual({f.name for f in fields(p)}, {"scope_commitment", "generation", "operation_id",
                        "digest", "expires", "send_allowed", "original_reply_allowed"})
        self.assertEqual((len(p.scope_commitment), len(p.digest)), (32, 32))
        self.assertNotIn(_TEXT, repr(p))
        self.assertIsNone(self.project())
        self.operator.revoke()
        self.assertFalse(self.grant.projection_current(p))

    def test_exact_commitment_deadline_rights_and_prompt(self):
        p = self.project()
        for bad in (replace(p, generation=uuid4().hex), replace(p, scope_commitment=bytes(32)),
                    replace(p, expires=monotonic()), replace(p, expires=monotonic() + 80),
                    replace(p, send_allowed=1), replace(p, original_reply_allowed=False)):
            self.assertIsNone(install_desktop_operation_permit(bad, route=self.route, origin=_ORIGIN))
        self.assertIsNone(install_desktop_operation_permit(p, route=self.route, origin=_ORIGIN + "1"))
        self.assertIsNone(install_desktop_operation_permit(p, route=replace(self.route, thread_id=uuid4().hex),
                                                           origin=_ORIGIN))
        permit = install_desktop_operation_permit(p, route=self.route, origin=_ORIGIN)
        self.assertIs(permit.verify_delivery(self.route, self.op, _TEXT), permit)
        for attempt in (_TEXT + " ", _TEXT.replace("e\u0301", "é"), _TEXT.replace("\n", "\r\n"),
                        _TEXT.replace("C", "c"), _TEXT + "\ud800"):
            self.assertIsNone(permit.verify_delivery(self.route, self.op, attempt))
        self.assertIsNone(permit.verify_delivery(replace(self.route), self.op, _TEXT))
        self.assertIsNone(permit.verify_delivery(self.route, str(uuid4()), _TEXT))
        with patch("mobile_desktop_operation_permit.monotonic", return_value=permit.expires):
            self.assertIsNone(permit.verify_delivery(self.route, self.op, _TEXT))

    def test_egress_drain_and_both_lifetimes(self):
        stage = LocalDesktopStage(object(), _labels({k:v for k,v in self.scope.items() if k != "generation"}),
                                  _ORIGIN, monotonic()+60)
        retirement = _StoreRetirement()
        p = self.project()
        permit = install_desktop_operation_permit(p, route=self.route, origin=_ORIGIN,
                                                 stage=stage, retirement=retirement)
        self.assertTrue(permit.live())
        retirement.retired.set()
        self.assertFalse(permit.live())
        retirement = _StoreRetirement()
        permit = install_desktop_operation_permit(p, route=self.route, origin=_ORIGIN,
                                                 stage=stage, retirement=retirement)
        started = Event()
        def revoke():
            permit.signal_cancel()
            started.set()
            permit.drain_egress()
        with ThreadPoolExecutor(1) as pool:
            with permit.egress(self.route, _ORIGIN) as live:
                self.assertIs(live, True)
                pending = pool.submit(revoke)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    pending.result(.04)
            pending.result(2)
        with permit.model_egress(_TEXT) as live:
            self.assertFalse(live)
        next_permit = install_desktop_operation_permit(p, route=self.route, origin=_ORIGIN,
                                                      stage=stage, retirement=retirement)
        self.assertTrue(next_permit.live())
        stage.signal_cancel()
        self.assertFalse(next_permit.live())


@unittest.skipUnless(_isolated(), "only a disposable loopback-only namespace")
class ExactOwnerTests(owner_fixture.DesktopOutboundOwnerTests):
    def open(self):
        at = monotonic()
        labels = _labels(dict(deployment="coordinator", desktop="desktop", device="device",
                              session="session", workspace="workspace", thread_id=self.thread))
        self.staged = LocalDesktopStage(object(), labels, _ORIGIN, at + 120)
        self.retirement = _StoreRetirement()
        return open_desktop_outbound_owner(enabled=True, workspace="workspace", assistant=self.app,
                                           workbench=self.workbench, local_model=self.provider,
                                           _retirement=self.retirement, _staged_scope=self.staged,
                                           _staged_deadline=at + 120)

    def exact(self):
        share = self.confirm()
        route = _ApprovedRoute(self.peer, "workspace", share.thread_id, share.generation, share.expires)
        _, review, native = _grant(route, self.op, self.prompt)
        p = native.export_exact_operation(review, _scope(route), origin=_ORIGIN)
        permit = install_desktop_operation_permit(p, route=route, origin=_ORIGIN,
                                                 stage=self.staged, retirement=self.retirement)
        self.assertIsNotNone(permit)
        return share, permit

    def accept_permit(self, share, permit, *, prompt=None):
        return self.owner.accept_verified_delivery(share=share, peer=self.peer, operation_id=self.op,
                                                    prompt=prompt or self.prompt, permit=permit)

    def cutoff(self, permit):
        permit.signal_cancel()
        self.retirement.drain()
        permit.drain_egress()

    def test_permit_required_before_any_local_store_or_model(self):
        share, permit = self.exact()
        self.assertIsNone(self.accept_permit(share, True))
        self.assertIsNone(self.accept_permit(share, None))
        self.assertIsNone(self.accept_permit(share, permit, prompt=self.prompt + " "))
        self.assertIsNone(self.accept_permit(share, replace(permit, _retirement=_StoreRetirement())))
        with self.app._tx():
            self.assertEqual(self.app._db.execute("SELECT count(*) FROM assistant_turn_operations").fetchone()[0], 0)
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.calls(), ())
        delivery = self.accept_permit(share, permit)
        self.assertIsNotNone(delivery)
        self.assertEqual(self.owner.submit(delivery), "complete")
        self.assertEqual(self.owner.original_reply(delivery), owner_fixture._ANSWER)
        self.cutoff(permit)
        self.assertIsNone(self.owner.original_reply(delivery))
        self.assertFalse(self.owner.release_delivery(delivery))
        self.assertEqual(len(self.calls()), 1)

    def test_parked_provider_cannot_send_any_model_body_after_cutoff(self):
        share, permit = self.exact()
        ref = self.accept_permit(share, permit)
        ready, proceed = Event(), Event()
        original = DesktopOperationPermit.model_egress

        @contextmanager
        def delay(current, prompt):
            ready.set()
            self.assertTrue(proceed.wait(2))
            with original(current, prompt) as live:
                yield live

        with patch.object(DesktopOperationPermit, "model_egress", delay), ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.owner.submit, ref)
            try:
                self.assertTrue(ready.wait(2))
                self.cutoff(permit)
            finally:
                proceed.set()
            self.assertIsNone(work.result(2))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.messages(), [("user", self.prompt)])

    def test_model_already_dispatched_but_no_late_assistant_store_or_take(self):
        share, permit = self.exact()
        ref = self.accept_permit(share, permit)
        started, proceed = Event(), Event()

        def answer(_):
            started.set()
            return 200 if proceed.wait(2) else 500

        self.response = answer
        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.owner.submit, ref)
            try:
                self.assertTrue(started.wait(2))
                self.cutoff(permit)
            finally:
                proceed.set()
            self.assertIsNone(work.result(2))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.messages(), [("user", self.prompt)])
        self.assertIsNone(self.owner.original_reply(ref))


@unittest.skipUnless(_isolated(), "only a disposable loopback-only namespace")
class TypedWireTests(relay_fixture.RealLoopbackCoordinator):
    def with_permit(self):
        self.assertTrue(self.approve())
        self.assertIsNone(self.transport.poll_verified(self.route))
        box, ref = self.phone()
        self.assertEqual(box.submit(ref, self.op, self.prompt), "waiting")
        _, review, issued = _grant(self.route, self.op, self.prompt)
        capsule = issued.export_exact_operation(review, _scope(self.route), origin=self.transport.endpoint)
        permit = install_desktop_operation_permit(capsule, route=self.route, origin=self.transport.endpoint)
        self.assertIsNotNone(permit)

        class AlreadyValidatedLocalControl:
            def bind_route(_, route, *, retirement):
                return (route is self.route and retirement is self.transport._store_retirement)

        # Tests the actual business codec, TLS and typed egress implementation
        # independently of the IPC source; no flag can create the typed permit.
        self.transport._operation_control = AlreadyValidatedLocalControl()
        self.transport._verify = permit.verify_delivery
        checked = self.transport.poll_verified(self.route)
        self.assertIs(checked.permit, permit)
        return permit, box, ref

    def test_typed_tls_publication_delivers_numeric_ack_and_exact_original(self):
        _, box, ref = self.with_permit()
        self.assertTrue(self.transport.publish(self.route, self.op, lambda *_: self.answer))
        self.assertEqual(box.read(ref, self.op), self.answer)

    def test_typed_tls_reply_assembled_but_zero_first_write_after_cancellation(self):
        permit, box, ref = self.with_permit()
        parked, again = Event(), Event()
        actual_egress = DesktopOperationPermit.egress
        writes = []
        send = ssl.SSLSocket.send

        @contextmanager
        def wait_then_write(current, route, origin):
            parked.set()
            self.assertTrue(again.wait(2))
            with actual_egress(current, route, origin) as live:
                yield live

        def watch(conn, data, *args, **kwargs):
            if bytes(data[:25]).startswith(b"POST /v1/desktop/publish "):
                writes.append(len(data))
            return send(conn, data, *args, **kwargs)

        with patch.object(DesktopOperationPermit, "egress", wait_then_write), \
             patch.object(ssl.SSLSocket, "send", watch), ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.transport.publish, self.route, self.op, lambda *_: self.answer)
            try:
                self.assertTrue(parked.wait(2))
                permit.signal_cancel()
                self.transport._store_retirement.drain()
                permit.drain_egress()
            finally:
                again.set()
            with self.assertRaises(ConnectionError):
                work.result(2)
        self.assertEqual(writes, [])
        self.assertIsNone(box.read(ref, self.op))


def load_tests(loader, _, __):
    return unittest.TestSuite([loader.loadTestsFromTestCase(ExactDesktopPermit), *(
        TypedWireTests(method) for method in (
            "test_typed_tls_publication_delivers_numeric_ack_and_exact_original",
            "test_typed_tls_reply_assembled_but_zero_first_write_after_cancellation",
        )
    ), *(
        ExactOwnerTests(method) for method in (
            "test_permit_required_before_any_local_store_or_model",
            "test_parked_provider_cannot_send_any_model_body_after_cutoff",
            "test_model_already_dispatched_but_no_late_assistant_store_or_take",
        )
    )])
