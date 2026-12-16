"""The native desktop approval drives the real local coordinator, not a relay first poll."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import shutil
import ssl
from tempfile import TemporaryDirectory
from threading import Event, current_thread
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der, _HOST
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_service import open_loopback_coordinator
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import DesktopOutboundLaunch, prepare_desktop_outbound, select_local_outbound_workspace
from mobile_sessions import MobileSessionStore
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from test_mobile_outbound_runtime import request
from windows_launcher import Backend


_PACE = Event()


@unittest.skipUnless(os.name == "posix" and shutil.which("openssl"), "local POSIX TLS fixture required")
class StagedDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (not _isolated() or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]):
            raise unittest.SkipTest("explicit loopback-only namespace/dedicated CA required")
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.assets)
        cls.server_der = _der(cls.assets / "primary.pem")
        cls.pin = DesktopCertificatePin("staged", "desktop", "workspace",
                                        sha256(_der(cls.assets / "desktop.pem")).hexdigest())

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.registry = self.folder / "registry"
        self.registry.mkdir(mode=0o700)
        self.assertTrue(enroll_desktop_certificate(
            enabled=True, confirmed=True, expected=self.pin, directory=self.registry))
        coordinator = self.enterContext(open_loopback_coordinator(
            enabled=True, confirmed=True, desktop_pin=self.pin, enrollment_directory=self.registry,
            server_name=_HOST, certfile=self.assets / "primary.pem", keyfile=self.assets / "primary.key",
            client_ca_pem=(self.assets / "client.pem").read_text(encoding="ascii")))
        sessions = MobileSessionStore(self.folder / "phone.sqlite", self.pin.workspace)
        self.assertTrue(coordinator.open_phone(
            confirmed=True, certfile=self.assets / "primary.pem", keyfile=self.assets / "primary.key",
            make_adapters=lambda endpoint, resolve: open_coordinator_phone_adapter(
                enabled=True, endpoint=endpoint, sessions=sessions, resolve=resolve)))
        claim = sessions.claim_invite(sessions.new_invite())
        pair = sessions.pending_pair()
        self.assertTrue(sessions.approve_pair(pair.pair_id, claim.comparison_code))
        phone = sessions.redeem_claim(claim.claim_secret)
        self.context = sessions.authorize_read(phone.session_secret)
        self.coordinator = coordinator

        self.db = self.folder / "app.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.thread = store.new_thread("既有专用会话")["id"]
            self.other = store.new_thread("同名不应授权")["id"]
        self.db.chmod(0o600)

        peer = DesktopOutboundPeer(self.pin.deployment, self.pin.desktop, phone.device_id, uuid4().hex)
        origin = "https://" + _HOST
        pin = OutboundIdentityPin(peer, self.pin.workspace, origin, sha256(self.server_der).hexdigest(),
                                  port=coordinator.port)
        channel = AuthenticatedChannel(replace(peer), self.pin.workspace, origin, monotonic() + 90,
                                       self.server_der, port=coordinator.port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.addCleanup(identity.revoke)
        self.operation, self.prompt = str(uuid4()), "独立核对本次合成内容"
        self.authorized_generations = []
        self.allowed = self.operation, self.prompt
        self.staged = dict(deployment=peer.deployment, desktop=peer.desktop, device=peer.device,
                           session=peer.session, workspace=self.pin.workspace, thread_id=self.thread)
        transport = open_loopback_desktop_https(
            enabled=True, identity=identity, channel=channel, port=coordinator.port,
            ca_pem=(self.assets / "server.pem").read_text(encoding="ascii"),
            certfile=self.assets / "desktop.pem", keyfile=self.assets / "desktop.key",
            verify_delivery=lambda route, op, text: (route.peer is identity.peer
                and route.thread_id == self.thread and (op, text) == self.allowed))
        self.respond = lambda: 200
        model_port, self.calls = self.enterContext(_synthetic_provider(lambda _: self.respond()))
        self.launch = select_local_outbound_workspace(enabled=True,
            launch=DesktopOutboundLaunch(self.pin.workspace, identity.peer, transport.endpoint,
                                         transport, "synthetic", model_port),
            db=self.db, thread_id=self.thread, confirmed_thread_id=self.thread)

    def stage(self, **scope_edits):
        return self.coordinator.stage_scope(self.staged | scope_edits, expires=monotonic() + 25.0,
                                             derive_authorize=self.confirm_operations, confirmed=True)

    def confirm_operations(self, scope):
        self.authorized_generations.append(scope)
        # This fixture represents an independently authorized exact SEND and
        # corresponding original reply. Activation alone grants neither.
        return lambda op, text: (op, text) == self.allowed

    def start(self, bridge):
        self.assertIsNotNone(bridge)
        backend = Backend(self.db, 0, desktop_outbound=replace(self.launch, staged_scope=bridge))
        self.addCleanup(backend.close)
        port = backend.start()
        return backend.desktop_outbound_owner, port

    def until(self, observe):
        deadline = monotonic() + 6
        while monotonic() < deadline:
            value = observe()
            if value:
                return value
            _PACE.wait(.02)
        self.fail("staged local lifecycle did not reach expected state")

    def test_native_button_registers_distinct_exact_generation_before_real_poll(self):
        import tkinter as tk
        from mobile_outbound_owner_dialog import open_native_outbound_review
        try:
            parent = tk.Tk()
        except tk.TclError:
            self.skipTest("native dialog requires an isolated Tk display")
        self.addCleanup(parent.destroy)
        parent.update()
        owner, port = self.start(self.stage())
        dialog = open_native_outbound_review(enabled=True, parent=parent, runtime=owner,
            thread_id=self.thread, scope_current=lambda review: review.thread_id == self.thread)
        self.assertIsNotNone(dialog)
        review = dialog._review
        self.assertEqual(owner.state(review), "pending")
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.authorized_generations, [])
        dialog._approve.invoke()  # Existing native "允许本次续聊" action.
        _, generation, box, ref = self.until(lambda: self.coordinator.resolve(self.context))
        self.assertNotEqual(generation, review.generation)
        self.assertEqual(self.authorized_generations, [self.staged | {"generation": generation}])

        self.assertIsNone(box.submit(ref, self.operation, "未确认的不同正文"))
        self.assertEqual(self.calls(), ())
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "waiting")
        self.until(lambda: box.status(ref, self.operation) == "reply")
        self.assertEqual(box.read(ref, self.operation), _ANSWER)
        self.assertTrue(box.acknowledge(ref, self.operation))
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "acknowledged")
        self.assertEqual(len(self.calls()), 1)
        code, history = request(port, "/api/assistant/threads/" + self.thread)
        self.assertEqual(code, 200)
        self.assertEqual([(m["role"], m["text"]) for m in history["messages"]],
                         [("user", self.prompt), ("assistant", _ANSWER)])
        dialog._revoke_button.invoke()
        self.assertEqual(owner.state(review), "ended")
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertIsNone(box.submit(ref, str(uuid4()), self.prompt))

    def test_wrong_staged_thread_does_not_open_or_contact_model(self):
        wrong = self.stage(thread_id=self.other)
        self.assertIsNotNone(wrong)
        with self.assertRaisesRegex(ValueError, "尚未独立确认"):
            prepare_desktop_outbound(replace(self.launch, staged_scope=wrong), workspace_db=self.db)
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertEqual(self.calls(), ())

    def test_native_decline_cancels_exact_stage_without_exporting_generation(self):
        bridge = self.stage()
        owner, _ = self.start(bridge)
        review = owner.prepare_review(self.thread)
        self.assertFalse(owner.approve(review, confirmed=False))
        self.assertEqual(owner.state(review), "ended")
        self.assertIsNone(owner.prepare_review(self.thread))
        self.assertEqual(self.authorized_generations, [])
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertEqual(self.calls(), ())

    def assert_stops_after_ack(self, action):
        bridge = self.stage()
        owner, _ = self.start(bridge)
        review = owner.prepare_review(self.thread)
        entered, resume = Event(), Event()
        workers = []
        application = type(bridge).activate

        def paused(bound, route, **kwargs):
            result = application(bound, route, **kwargs)
            if result is not True:
                return result
            workers.append(current_thread())
            entered.set()
            if not resume.wait(8):
                raise AssertionError("activation fixture not released")
            return result

        with patch.object(type(bridge), "activate", paused), \
             patch.object(self.launch.transport, "poll_verified", wraps=self.launch.transport.poll_verified) as poll:
            try:
                self.assertTrue(owner.approve(review, confirmed=True))
                self.assertTrue(entered.wait(5))
                self.assertIsNone(self.coordinator.resolve(self.context))  # No authenticated poll yet.
                action(owner, review)
            finally:
                resume.set()
            [worker] = workers
            worker.join(6)
            self.assertFalse(worker.is_alive())
            self.assertEqual(owner.state(review), "ended")
            poll.assert_not_called()
        self.assertEqual(self.calls(), ())
        self.assertIsNone(self.coordinator.resolve(self.context))

    def test_revocation_after_activation_ack_before_first_poll_never_polls(self):
        def revoke(owner, review):
            self.assertTrue(owner.revoke(review))
            self.assertEqual(owner.state(review), "ended")
        self.assert_stops_after_ack(revoke)

    def test_workspace_permission_drift_after_activation_ack_never_polls(self):
        self.assert_stops_after_ack(lambda _owner, _review: self.db.chmod(0o640))

    def test_coordinator_revoke_mid_inference_does_not_save_late_assistant_reply(self):
        entered, resume = Event(), Event()

        def pause_model():
            entered.set()
            return 200 if resume.wait(8) else 503

        self.respond = pause_model
        bridge = self.stage()
        owner, port = self.start(bridge)
        review = owner.prepare_review(self.thread)
        self.assertTrue(owner.approve(review, confirmed=True))
        _, _, box, ref = self.until(lambda: self.coordinator.resolve(self.context))

        def history():
            return [(m["role"], m["text"]) for m in
                    request(port, "/api/assistant/threads/" + self.thread)[1]["messages"]]

        try:
            self.assertEqual(box.submit(ref, self.operation, self.prompt), "waiting")
            self.assertTrue(entered.wait(5))
            self.assertEqual(history(), [("user", self.prompt)])
            self.coordinator.revoke()  # Independent from the desktop GUI.
            self.assertIsNone(self.coordinator.resolve(self.context))
        finally:
            resume.set()
        self.assertTrue(owner._stopped.wait(5))
        self.assertEqual(history(), [("user", self.prompt)])
        self.assertIsNone(box.read(ref, self.operation))
        self.assertEqual(len(self.calls()), 1)
