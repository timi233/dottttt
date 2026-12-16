"""Portable native controls on the real existing relay + desktop worker.

Synthetic certs/model, isolated loopback only. Running Windows launcher.Backend
under this Linux namespace isn't validation of Windows NTFS, GUI, or transport
between computers. The desktop stage and poll/ready/publish wire remain the
existing implementation; local native grant never comes from an HTTP field.
"""
from contextlib import closing
from dataclasses import replace
import os
import shutil
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_coordinator_operator import _verify_loopback_server
from mobile_desktop_operation_permit import open_native_desktop_operation_control
from mobile_native_operation_authority import open_native_operation_authority
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, bind_outbound_identity
from mobile_outbound_runtime import select_local_outbound_workspace
import test_mobile_outbound_staged_desktop as fixture
from test_mobile_local_provider_composed import _ANSWER


@unittest.skipUnless(os.name == "posix" and shutil.which("openssl"), "private coordinator fixture")
class PortableNativeOutbound(unittest.TestCase):
    setUpClass = classmethod(fixture.StagedDesktopTests.setUpClass.__func__)
    until = fixture.StagedDesktopTests.until
    start = fixture.StagedDesktopTests.start

    def setUp(self):
        fixture.StagedDesktopTests.setUp(self)
        original = self.launch
        old = original.transport._identity
        pin = old._pin
        old.revoke()
        # Prove the actual temporarily listening distinct POSIX coordinator.
        # The desktop's own API below never receives its registry pathname.
        ca = (self.assets / "server.pem").read_text(encoding="ascii")
        der = _verify_loopback_server(pin, fixture._HOST, ca, self.assets / "desktop.pem",
                                      self.assets / "desktop.key")
        channel = AuthenticatedChannel(replace(pin.peer), pin.workspace, pin.coordinator,
                                       monotonic() + 90, der, port=pin.port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.assertIsNotNone(identity)
        self.addCleanup(identity.revoke)
        # Creating the portable control does not read a file, dial a socket,
        # or require Linux's inherited peer credentials/SEQPACKET.
        with patch("os.open", side_effect=AssertionError("desktop control opened a file")), patch(
                "socket.socketpair", side_effect=AssertionError("desktop control used inherited IPC")):
            self.control = open_native_desktop_operation_control(enabled=True, confirmed=True,
                scope=self.staged.copy(), origin=f"{pin.coordinator}:{pin.port}", expires=monotonic() + 75)
        self.assertIsNotNone(self.control)
        transport = open_loopback_desktop_https(
            enabled=True, identity=identity, channel=channel, port=pin.port, ca_pem=ca,
            certfile=self.assets / "desktop.pem", keyfile=self.assets / "desktop.key", operation_control=self.control)
        self.addCleanup(transport.close)
        self.launch = select_local_outbound_workspace(enabled=True,
            launch=replace(original, workspace_target=None, peer=identity.peer, transport=transport),
            db=self.db, thread_id=self.thread, confirmed_thread_id=self.thread)
        self.relay_native = open_native_operation_authority(enabled=True)
        self.addCleanup(self.relay_native.revoke)
        self.relay_grant = self.relay_scope = None

    def _derive(self, scope):
        self.relay_scope = scope
        return self.relay_check

    def relay_check(self, operation, prompt):
        grant = self.relay_grant
        return grant is not None and grant.authorize(operation, prompt)

    def start_approved(self):
        bridge = self.coordinator.stage_scope(self.staged.copy(), expires=monotonic() + 50.0,
                                              confirmed=True, derive_authorize=self._derive)
        owner, port = self.start(bridge)
        self.assertIsNotNone(owner)
        review = owner.prepare_review(self.thread)
        self.assertIsNotNone(review)
        self.assertIsNone(self.control.prepare_review(operation_id=self.operation, prompt=self.prompt))
        self.assertIsNone(self.coordinator.resolve(self.context))
        self.assertEqual(self.calls(), ())
        self.assertTrue(owner.approve(review, confirmed=True))
        acquired = self.until(lambda: self.coordinator.resolve(self.context))
        return owner, acquired[2], acquired[3]

    def relay_authorize(self, prompt=None):
        review = self.relay_native.propose(scope=self.relay_scope, operation_id=self.operation,
                                           prompt=self.prompt if prompt is None else prompt)
        self.assertIsNotNone(review)
        self.relay_grant = self.relay_native.confirm(review, confirmed=True, allow_send=True,
                                                    allow_original_reply=True)
        self.assertIsNotNone(self.relay_grant)

    def desktop_authorize(self):
        # These are locally supplied exact labels / reviewed text, not
        # a purported permission delivered on the poll response.
        review = self.control.prepare_review(operation_id=self.operation, prompt=self.prompt)
        self.assertIsNotNone(review)
        self.assertEqual(review.scope, self.relay_scope)
        self.assertIsNotNone(self.control.confirm(review, confirmed=True,
                                                  allow_send=True, allow_original_reply=True))

    def history(self, thread=None):
        with closing(AssistantStore(self.db)) as read:
            return [(row["role"], row["text"]) for row in read.history(thread or self.thread)]

    def test_independent_native_exact_text_runs_existing_tls_worker_and_original_receipt(self):
        with closing(AssistantStore(self.db)) as seed:
            seed.append(self.thread, "user", "Existing history must not enter the provider")
            seed.append(self.other, "user", "Unselected conversation must stay private")
        _, box, ref = self.start_approved()
        self.desktop_authorize()
        self.relay_authorize()
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "waiting")
        self.until(lambda: box.status(ref, self.operation) == "reply")
        self.assertEqual(box.read(ref, self.operation), _ANSWER)
        self.assertEqual(box.read(ref, self.operation), _ANSWER)
        self.assertTrue(box.acknowledge(ref, self.operation))
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "acknowledged")
        self.assertEqual(len(self.calls()), 1)
        model = self.calls()[0][1]
        self.assertEqual([item["role"] for item in model["messages"]], ["system", "user"])
        self.assertEqual(model["messages"][1]["content"], self.prompt)
        self.assertEqual(self.history(), [("user", "Existing history must not enter the provider"),
                                        ("user", self.prompt), ("assistant", _ANSWER)])
        self.assertEqual(self.history(self.other), [("user", "Unselected conversation must stay private")])

    def test_relay_allow_flags_and_tls_cannot_send_new_text_without_native_operation_approval(self):
        owner, box, ref = self.start_approved()
        self.relay_authorize()
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "waiting")
        self.assertTrue(owner._stopped.wait(5))
        self.assertEqual(self.history(), [])
        self.assertEqual(self.calls(), ())
        self.assertNotEqual(box.status(ref, self.operation), "reply")

    def test_preapproved_operation_cannot_authorize_a_different_wire_prompt(self):
        owner, box, ref = self.start_approved()
        self.desktop_authorize()
        other_prompt = "Different relay text that the native user never reviewed"
        self.relay_authorize(other_prompt)
        self.assertEqual(box.submit(ref, self.operation, other_prompt), "waiting")
        self.assertTrue(owner._stopped.wait(5))
        self.assertEqual(self.history(), [])
        self.assertEqual(self.calls(), ())
        self.assertNotEqual(box.status(ref, self.operation), "reply")

    def test_native_withdrawal_after_model_has_prompt_does_not_save_or_publish_late_reply(self):
        arrived, answer = Event(), Event()

        def hold():
            arrived.set()
            return 200 if answer.wait(6) else 503

        self.respond = hold
        owner, box, ref = self.start_approved()
        self.desktop_authorize()
        self.relay_authorize()
        self.assertEqual(box.submit(ref, self.operation, self.prompt), "waiting")
        try:
            self.assertTrue(arrived.wait(5))
            self.assertEqual(self.history(), [("user", self.prompt)])
            self.assertTrue(self.control.revoke(confirmed=True))
        finally:
            answer.set()
        self.assertTrue(owner._stopped.wait(5))
        self.assertEqual(self.history(), [("user", self.prompt)])
        self.assertIsNone(box.read(ref, self.operation))
        self.assertEqual(len(self.calls()), 1)

    def test_native_control_refuses_ambiguous_server_trust_without_dial_or_binding(self):
        transport = self.launch.transport
        unattached = open_native_desktop_operation_control(enabled=True, confirmed=True,
            scope=self.staged.copy(), origin=transport.endpoint, expires=monotonic() + 25)
        self.assertIsNotNone(unattached)
        ambiguous = (self.assets / "server.pem").read_text(encoding="ascii") + (
            self.assets / "client.pem").read_text(encoding="ascii")
        with patch("socket.socket", side_effect=AssertionError("invalid trust attempted to dial")):
            with self.assertRaises(ValueError):
                open_loopback_desktop_https(enabled=True, identity=transport._identity,
                    channel=transport._channel, port=self.coordinator.port, ca_pem=ambiguous,
                    certfile=self.assets / "desktop.pem", keyfile=self.assets / "desktop.key",
                    operation_control=unattached)
        self.assertIsNone(unattached._identity)
