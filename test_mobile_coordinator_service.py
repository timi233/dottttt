"""Disposable local certificates and exact production desktop codec."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPSConnection, RemoteDisconnected
import json
from pathlib import Path
import os
import shutil
import ssl
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der, _HOST
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate, revoke_desktop_certificate
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_coordinator_service import StagedCoordinatorScope, open_loopback_coordinator
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_outbound_client import _ApprovedRoute
from mobile_outbound_https import open_loopback_desktop_https, _scope
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_sessions import MobileSessionStore, SessionContext


class InertCoordinator(unittest.TestCase):
    def test_inert_without_two_explicit_local_switches(self):
        with patch("mobile_coordinator_service._tls", side_effect=AssertionError("touched TLS")):
            self.assertIsNone(open_loopback_coordinator())
            self.assertIsNone(open_loopback_coordinator(enabled=True))
            self.assertIsNone(open_loopback_coordinator(enabled=1, confirmed=True))


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "private disposable POSIX TLS test fixture required")
class RealLoopbackCoordinator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("dedicated trust without ambient CAs required")
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.assets)
        cls.server_der = _der(cls.assets / "primary.pem")
        cls.pin = DesktopCertificatePin("test", "desktop", "workspace",
                                        sha256(_der(cls.assets / "desktop.pem")).hexdigest())

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.registry = dict(expected=self.pin, directory=directory, confirmed=True)
        self.assertTrue(enroll_desktop_certificate(enabled=True, **self.registry))
        self.service = self.enterContext(open_loopback_coordinator(
            enabled=True, confirmed=True, desktop_pin=self.pin, enrollment_directory=directory,
            server_name=_HOST, certfile=self.assets / "primary.pem", keyfile=self.assets / "primary.key",
            client_ca_pem=(self.assets / "client.pem").read_text(encoding="ascii")))
        self.assertEqual(self.service._desktop_server.server_address, ("127.0.0.1", self.service.port))
        self.device, self.session = uuid4().hex, uuid4().hex
        self.thread, self.generation = uuid4().hex, uuid4().hex
        self.op, self.prompt, self.answer = str(uuid4()), "合成消息", "合成回复"
        self.allowed = lambda op, text: (op, text) == (self.op, self.prompt)
        self.context = SessionContext(self.device, self.pin.workspace)
        self.transport, self.route = self.desktop()

    def desktop(self, **attrs):
        peer = replace(DesktopOutboundPeer(self.pin.deployment, self.pin.desktop, self.device, self.session),
                       **attrs)
        origin = "https://" + _HOST
        pin = OutboundIdentityPin(peer, self.pin.workspace, origin, sha256(self.server_der).hexdigest(),
                                  port=self.service.port)
        channel = AuthenticatedChannel(peer, self.pin.workspace, origin, monotonic() + 90,
                                       self.server_der, port=self.service.port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        transport = open_loopback_desktop_https(
            enabled=True, identity=identity, channel=channel, port=self.service.port,
            ca_pem=(self.assets / "server.pem").read_text(encoding="ascii"),
            certfile=self.assets / "desktop.pem", keyfile=self.assets / "desktop.key",
            verify_delivery=lambda route, op, text: self.allowed(op, text))
        self.addCleanup(transport.close)
        route = _ApprovedRoute(identity.peer, self.pin.workspace, self.thread,
                               self.generation, monotonic() + 60)
        return transport, route

    def approve(self, route=None, **options):
        return self.service.approve_scope(_scope(route or self.route), **{
            "expires": monotonic() + 60, "authorize": self.allowed, "confirmed": True, **options,
        })

    def phone(self):
        identity = self.service.resolve(self.context)
        self.assertIsNotNone(identity)
        thread, generation, box, ref = identity
        self.assertEqual((thread, generation), (self.thread, self.generation))
        return box, ref

    def approved_delivery(self):
        self.assertTrue(self.approve())
        self.assertIsNone(self.service.resolve(self.context))
        self.assertIsNone(self.transport.poll_verified(self.route))
        box, ref = self.phone()
        self.assertEqual(box.submit(ref, self.op, self.prompt), "waiting")
        self.assertEqual(self.transport.poll_verified(self.route).operation_id, self.op)
        return box, ref

    def test_exact_codec_real_tls_and_same_scope_acknowledgement(self):
        box, ref = self.approved_delivery()
        self.assertIsNone(self.service.resolve(replace(self.context, device_id=uuid4().hex)))
        self.assertIsNone(self.service.resolve(replace(self.context, workspace_scope="other")))
        takes = Mock(return_value=self.answer)
        self.assertTrue(self.transport.publish(self.route, self.op, takes))
        takes.assert_called_once_with(self.route, self.op)
        self.assertEqual(box.status(ref, self.op), "reply")
        self.assertFalse(box.acknowledge(ref, self.op))  # A positive publish did not imply phone receipt.
        self.assertEqual(box.read(ref, self.op), self.answer)
        self.assertTrue(box.acknowledge(ref, self.op))
        self.assertEqual(box.submit(ref, self.op, self.prompt), "acknowledged")
        self.assertIsNone(self.transport.poll_verified(self.route))

    def test_scope_is_not_learned_from_valid_certificate_or_first_poll(self):
        self.assertFalse(self.approve(confirmed=False))
        with self.assertRaises(ConnectionError):
            self.transport.poll_verified(self.route)
        self.assertTrue(self.approve())  # The unsolicited poll did not create/consume a grant.
        wrong, route = self.desktop(device=uuid4().hex)
        with self.assertRaises(ConnectionError):
            wrong.poll_verified(route)
        self.assertIsNone(self.service.resolve(self.context))
        right, route = self.desktop()
        self.assertIsNone(right.poll_verified(route))
        self.assertIsNotNone(self.service.resolve(self.context))
        self.assertFalse(self.approve())

    def test_durable_desktop_revoke_blocks_already_retained_phone_capability_and_reply(self):
        box, ref = self.approved_delivery()
        self.assertTrue(self.transport.publish(self.route, self.op, lambda *_: self.answer))
        self.assertEqual(box.status(ref, self.op), "reply")
        self.assertTrue(revoke_desktop_certificate(**self.registry))
        self.assertIsNone(box.read(ref, self.op))
        self.assertIsNone(self.service.resolve(self.context))
        self.assertFalse(self.approve())

    def test_explicit_service_revoke_stops_before_desktop_take(self):
        box, ref = self.approved_delivery()
        self.service.revoke()
        takes = Mock(return_value=self.answer)
        with self.assertRaises(ConnectionError):
            self.transport.publish(self.route, self.op, takes)
        takes.assert_not_called()
        self.assertIsNone(box.read(ref, self.op))
        self.assertFalse(self.approve())

    def pair_phone(self):
        sessions = MobileSessionStore(self.assets / (uuid4().hex + ".sqlite"), self.pin.workspace)
        self.assertTrue(self.service.open_phone(
            confirmed=True, certfile=self.assets / "primary.pem", keyfile=self.assets / "primary.key",
            make_adapters=lambda endpoint, resolve: open_coordinator_phone_adapter(
                enabled=True, endpoint=endpoint, sessions=sessions, resolve=resolve)))
        origin = self.service.phone_origin
        port = int(origin.rsplit(":", 1)[1])
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cafile=self.assets / "server.pem")
        # These disposable certificates have a DNS SAN for the desktop leg;
        # the loopback-only phone fixture verifies the test CA instead of hostname.
        tls.check_hostname = False

        def post(target, body, *, cookie=None, proof=None):
            headers = {"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin",
                       "Sec-Fetch-Mode": "same-origin", "Sec-Fetch-Dest": "empty"}
            if cookie is not None:
                headers["Cookie"] = cookie
            if proof is not None:
                headers["X-Dot-Mobile-Chat-CSRF"] = proof
            if target == BOOTSTRAP_ROUTE:
                headers["X-Dot-Mobile-Chat-Bootstrap"] = "v1"
            conn = HTTPSConnection("127.0.0.1", port, context=tls, timeout=3)
            try:
                conn.request("POST", target, body=json.dumps(body).encode(), headers=headers)
                with conn.getresponse() as response:
                    return response.status, json.loads(response.read()), response.getheader("Set-Cookie")
            finally:
                conn.close()

        invite = sessions.new_invite()
        status, claim, _ = post(CLAIM_ROUTE, {"invite": invite})
        self.assertEqual(status, 200)
        pair = sessions.pending_pair()
        self.assertEqual(claim["code"], pair.comparison_code)
        self.assertTrue(sessions.approve_pair(pair.pair_id, pair.comparison_code))
        status, _, cookie = post(REDEEM_ROUTE, {"claim": claim["claim"]})
        self.assertEqual(status, 200)
        self.device, = sessions.devices()
        self.context = SessionContext(self.device, self.pin.workspace)
        self.transport, self.route = self.desktop()
        return post, cookie.partition(";")[0]

    def browser(self, *, provide_boot=False):
        post, cookie = self.pair_phone()
        self.assertTrue(self.approve())
        self.assertIsNone(self.transport.poll_verified(self.route))
        status, boot, _ = post(BOOTSTRAP_ROUTE, {}, cookie=cookie)
        self.assertEqual(status, 200)
        op = {"thread_id": self.thread, "operation_id": self.op}
        status, body, _ = post(SEND_ROUTE, dict(op, prompt=self.prompt), cookie=cookie, proof=boot["send_csrf"])
        self.assertEqual((status, body), (200, {"state": "waiting"}))
        self.assertEqual(self.transport.poll_verified(self.route).operation_id, self.op)
        self.assertTrue(self.transport.publish(self.route, self.op, lambda *_: self.answer))

        def read():
            return post(REPLY_ROUTE, op, cookie=cookie, proof=boot["reply_csrf"])

        def ack():
            return post(ACK_ROUTE, op, cookie=cookie, proof=boot["ack_csrf"])

        def bootstrap():
            return post(BOOTSTRAP_ROUTE, {}, cookie=cookie)

        return (read, ack, bootstrap) if provide_boot else (read, ack)

    def test_boot_recovery_does_not_read_ack_or_disclose_text(self):
        read, ack, boot = self.browser(provide_boot=True)
        for _ in range(2):
            status, result, _ = boot()
            self.assertEqual(status, 200)
            self.assertEqual(result["recoverable_reply"], {"operation_id": self.op, "can_continue": True})
            self.assertEqual(set(result), {"thread_id", "generation", "expires_at", "send_csrf",
                                           "reply_csrf", "ack_csrf", "recoverable_reply"})
            self.assertNotIn(self.prompt, str(result))
            self.assertNotIn(self.answer, str(result))
            self.assertEqual(ack()[0], 403)
        self.assertEqual(read()[:2], (200, {"text": self.answer}))
        self.assertEqual(ack()[:2], (200, {"state": "acknowledged"}))
        self.assertNotIn("recoverable_reply", boot()[1])
        self.assertEqual(read()[:2], (200, {"state": "acknowledged"}))
        self.assertIsNone(self.transport.poll_verified(self.route))

    def test_prebuilt_recovery_boot_cannot_leave_after_scope_revoke(self):
        _, _, boot = self.browser(provide_boot=True)
        parked, proceed = Event(), Event()
        release = self.service._release

        def pause(conn, packet, *, phase, operation, deadline):
            if phase == "reply" and operation == self.op and b'"recoverable_reply":' in packet:
                parked.set()
                if not proceed.wait(3):
                    raise TimeoutError("test did not resume egress")
            return release(conn, packet, phase=phase, operation=operation, deadline=deadline)

        with patch.object(self.service, "_release", side_effect=pause), ThreadPoolExecutor(1) as pool:
            response = pool.submit(boot)
            try:
                self.assertTrue(parked.wait(2))
                self.assertTrue(self.service.revoke_device(self.device))
            finally:
                proceed.set()
            with self.assertRaises(RemoteDisconnected):
                response.result(timeout=3)
        self.assertEqual(boot()[0], 403)

    def test_phone_mount_uses_real_pairing_reply_and_separate_ack_path(self):
        read, ack = self.browser()
        self.assertEqual(read()[:2], (200, {"text": self.answer}))
        self.assertEqual(ack()[:2], (200, {"state": "acknowledged"}))
        self.assertEqual(read()[:2], (200, {"state": "acknowledged"}))

    def test_browser_text_built_before_revoke_never_leaves_on_wire(self):
        read, _ = self.browser()
        parked, proceed = Event(), Event()
        release = self.service._release
        blocked = []

        def pause(conn, packet, *, phase, operation, deadline):
            if phase == "reply" and operation == self.op:
                blocked.append(json.dumps(self.answer).encode() in packet)
                parked.set()
                if not proceed.wait(3):
                    raise TimeoutError("test did not resume egress")
            return release(conn, packet, phase=phase, operation=operation, deadline=deadline)

        with patch.object(self.service, "_release", side_effect=pause), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(read)
            try:
                self.assertTrue(parked.wait(2))
                self.assertEqual(blocked, [True])
                self.assertTrue(revoke_desktop_certificate(**self.registry))
            finally:
                proceed.set()
            with self.assertRaises(RemoteDisconnected):
                pending.result(timeout=3)

    def test_prebuilt_reply_is_not_released_after_a_separate_ack(self):
        read, ack = self.browser()
        parked, proceed = Event(), Event()
        release = self.service._release

        def pause(conn, packet, *, phase, operation, deadline):
            if phase == "reply" and operation == self.op:
                parked.set()
                if not proceed.wait(3):
                    raise TimeoutError("test did not resume egress")
            return release(conn, packet, phase=phase, operation=operation, deadline=deadline)

        with patch.object(self.service, "_release", side_effect=pause), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(read)
            try:
                self.assertTrue(parked.wait(2))
                self.assertEqual(ack()[:2], (200, {"state": "acknowledged"}))
            finally:
                proceed.set()
            with self.assertRaises(RemoteDisconnected):
                pending.result(timeout=3)


    def stage(self, **changes):
        six = _scope(self.route)
        six.pop("generation")
        return self.service.stage_scope(six, **{
            "expires": monotonic() + 45, "derive_authorize": lambda _: self.allowed,
            "confirmed": True, **changes,
        })

    def test_staged_route_remains_denied_until_native_approval_and_first_tls_poll(self):
        self.assertIsNone(self.stage())  # a live enrolled desktop alone is not a paired handset
        post, cookie = self.pair_phone()
        built = Mock(side_effect=lambda scope: self.allowed)
        self.assertIsNone(self.stage(confirmed=False))
        stage = self.stage(derive_authorize=built)
        self.assertIs(type(stage), StagedCoordinatorScope)
        self.assertTrue(stage.live())
        self.assertTrue(stage.matches_scope(self.route.workspace, self.route.peer, self.service.desktop_origin,
                                            self.route.thread_id))
        self.assertFalse(stage.matches_scope(self.route.workspace, self.route.peer, self.service.desktop_origin,
                                             uuid4().hex))
        self.assertIsNone(self.stage())
        self.assertFalse(self.approve())  # no switching to the old direct scope primitive
        self.assertEqual(post(BOOTSTRAP_ROUTE, {}, cookie=cookie)[0], 403)
        with self.assertRaises(ConnectionError):
            self.transport.poll_verified(self.route)
        built.assert_not_called()
        self.transport, self.route = self.desktop()
        self.assertTrue(stage.activate(self.route, expires=monotonic() + 25))
        self.assertFalse(stage.activate(self.route))
        built.assert_called_once_with(_scope(self.route))
        self.assertEqual(post(BOOTSTRAP_ROUTE, {}, cookie=cookie)[0], 403)
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.assertEqual(post(BOOTSTRAP_ROUTE, {}, cookie=cookie)[0], 200)
        box, ref = self.phone()
        self.assertIsNone(box.submit(ref, self.op, "未获批准的不同正文"))
        self.assertEqual(box.submit(ref, self.op, self.prompt), "waiting")
        self.assertEqual(self.transport.poll_verified(self.route).operation_id, self.op)
        stage.cancel()
        self.assertFalse(stage.live())
        self.assertIsNone(box.read(ref, self.op))

    def test_mismatched_trusted_activation_consumes_permit_without_other_scope(self):
        self.pair_phone()
        stage = self.stage()
        wrong = replace(self.route, thread_id=uuid4().hex)
        self.assertFalse(stage.activate(wrong))
        self.assertFalse(stage.activate(self.route))
        self.assertFalse(stage.live())
        self.assertIsNone(self.stage())
        self.assertFalse(self.approve())

    def test_staged_expiry_is_permanent_and_does_not_create_box(self):
        self.pair_phone()
        stage = self.stage()
        with patch("mobile_coordinator_service.monotonic", return_value=stage.expires):
            self.assertFalse(stage.live())
            self.assertFalse(stage.activate(self.route))
            self.service._tick()
        self.assertFalse(stage.activate(self.route))
        self.assertIsNone(self.stage())

    def test_desktop_enrollment_revoked_between_staging_and_native_activation(self):
        self.pair_phone()
        stage = self.stage()
        self.assertTrue(revoke_desktop_certificate(**self.registry))
        self.assertFalse(stage.activate(self.route))
        self.assertIsNone(self.service.resolve(self.context))
        self.assertFalse(stage.live())

    def test_operator_cancel_during_deferred_builder_does_not_commit(self):
        self.pair_phone()
        parked, proceed = Event(), Event()

        def derive(scope):
            parked.set()
            if not proceed.wait(3):
                raise TimeoutError("test did not resume staged owner")
            self.assertEqual(scope, _scope(self.route))
            return self.allowed

        stage = self.stage(derive_authorize=derive)
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(stage.activate, self.route)
            try:
                self.assertTrue(parked.wait(2))
                stage.signal_cancel()
                stage.cancel()
                self.assertFalse(stage.live())
            finally:
                proceed.set()
            self.assertFalse(pending.result(timeout=3))
        self.assertIsNone(self.service.resolve(self.context))
        self.assertIsNone(self.stage())
