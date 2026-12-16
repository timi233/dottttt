"""Two genuine, separate localhost TLS legs plus the existing desktop worker.

Cloud synthetic evidence only. Neither endpoint is reachable from a second
computer. Native controls select the same existing app and exact operation;
the phone never authorizes a desktop delivery merely by posting a request.
"""
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from evidence.mobile.run_enrolled_pairing_provisional_wire import (
    HANDSET_HOST, PairFixture, decode_complete, fixture_certs,
)
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _der
from mobile_coordinator_operator import _verify_loopback_server
from mobile_coordinator_service import open_loopback_coordinator
from mobile_desktop_operation_permit import open_native_desktop_operation_control
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE
from mobile_enrolled_pairing_listener import _PairingRelease
from mobile_enrolled_phone_request import PhoneRequestAction as Action
from mobile_enrolled_relay_text import open_enrolled_mailbox_text_channel
from mobile_enrolled_text import open_enrolled_text_channel
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import (
    DesktopOutboundLaunch, DesktopOutboundRuntime, prepare_desktop_outbound, select_local_outbound_workspace,
)
from mobile_readonly_protocol import REDEEM_ROUTE
from server import Workbench
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


_SEND, _REPLY = Action.ENROLLED_SEND.value, Action.ENROLLED_REPLY.value
_TEXT = "仅传入本轮文字，无历史。"
_OLD, _OTHER = "既有同会话私人文字", "另一个会话的私人文字"


class JoinedPairFixture(PairFixture):
    def desktop_verifier(self, stack, assets, directory, pin, tls):
        # Use the product's explicit enrolled-only coordinator entry; its
        # verifier is independently registered and not taken from the phone.
        self.coordinator = stack.enter_context(open_loopback_coordinator(
            enabled=True, confirmed=True, enrolled_only=True, desktop_pin=pin, enrollment_directory=directory,
            server_name=_HOST, certfile=assets / "primary.pem", keyfile=assets / "primary.key",
            client_ca_pem=(assets / "client.pem").read_text(encoding="ascii")))
        return self.coordinator.desktop_verifier_for_enrolled_pairing(confirmed=True)


@unittest.skipUnless(os.name == "posix" and shutil.which("openssl"), "private enrolled relay fixture")
class EnrolledMailbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _isolated() or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("isolated network namespace/dedicated roots required")
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        fixture_certs(cls.assets)

    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.phone = JoinedPairFixture(stack, self.assets, self.root, "success")
        provisional = decode_complete(self.phone.post(REDEEM_ROUTE, self.phone.prepare()))
        self.assertEqual(provisional[1], {"state": "provisional", "attempt": self.phone.attempt})
        self.cookie = provisional[2][b"set-cookie"].split(b";", 1)[0].decode("ascii")
        confirmed = decode_complete(self.phone.post(CONFIRM_ROUTE, {"attempt": self.phone.attempt}, cookie=self.cookie))
        self.assertEqual(confirmed[1], {"state": "paired", "attempt": self.phone.attempt})

        self.path = self.root / "app.sqlite"
        self.app = stack.enter_context(closing(AssistantStore(self.path)))
        self.thread = self.app.new_thread("本轮选择的真实应用会话")["id"]
        self.other = self.app.new_thread("不同会话")["id"]
        self.app.append(self.thread, "user", _OLD)
        self.app.append(self.other, "user", _OTHER)
        self.path.chmod(0o600)
        self.wb = stack.enter_context(closing(Workbench(self.path)))
        self.owner = stack.enter_context(open_enrolled_conversation_owner(enabled=True, confirmed=True,
            listener=self.phone.handle, assistant=self.app, workbench=self.wb))
        self.scope = self.owner.grant(self.owner.review(self.owner.phone(), self.thread), confirmed=True)
        self.assertIsNotNone(self.scope)

        service = self.coordinator = self.phone.coordinator
        verifier = self.phone.pairing._desktop
        self.assertIsNotNone(verifier)
        self.assertIsNone(service.desktop_verifier_for_enrolled_pairing())
        self.assertFalse(service.open_phone(confirmed=True, make_adapters=lambda *_: self.fail("stock mounted")))
        peer = DesktopOutboundPeer(verifier._pin.deployment, verifier._pin.desktop,
                                   self.scope.phone.device_id, uuid4().hex)
        labels = dict(zip(("deployment", "desktop", "device", "session", "workspace", "thread_id"),
                          (peer.deployment, peer.desktop, peer.device, peer.session, verifier._pin.workspace, self.thread)))
        self.assertFalse(service.approve_scope(labels | {"generation": uuid4().hex}, expires=monotonic() + 40,
            confirmed=True, authorize=lambda *_: self.fail("raw scope used")))
        self.relay = open_enrolled_mailbox_text_channel(enabled=True, confirmed=True, owner=self.owner,
            coordinator=service, peer=peer, scope=self.scope)
        self.assertIsNotNone(self.relay)
        self.assertIsNone(service.desktop_verifier_for_enrolled_pairing(confirmed=True))
        stack.callback(self.relay.close)
        model_port, self.calls = stack.enter_context(_synthetic_provider(lambda _: 200))
        port, origin = service.port, "https://" + _HOST
        pin = OutboundIdentityPin(peer, verifier._pin.workspace, origin,
                                  sha256(_der(self.assets / "primary.pem")).hexdigest(), port=port)
        ca = (self.assets / "server.pem").read_text(encoding="ascii")
        cert, key = self.assets / "desktop.pem", self.assets / "desktop.key"
        der = _verify_loopback_server(pin, _HOST, ca, cert, key)
        channel = AuthenticatedChannel(replace(peer), pin.workspace, origin, monotonic() + 90, der, port=port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.assertIsNotNone(identity)
        stack.callback(identity.revoke)
        self.stage = self.relay.stage(expires=monotonic() + 45, confirmed=True)
        self.assertIsNotNone(self.stage)
        self.control = open_native_desktop_operation_control(enabled=True, confirmed=True,
            scope=labels,
            origin=service.desktop_origin, expires=monotonic() + 65, local_stage=self.stage)
        self.assertIsNotNone(self.control)
        transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=port,
            ca_pem=ca, certfile=cert, keyfile=key, operation_control=self.control)
        stack.callback(transport.close)
        launch = select_local_outbound_workspace(enabled=True, db=self.path, thread_id=self.thread,
            confirmed_thread_id=self.thread, launch=DesktopOutboundLaunch(
                pin.workspace, identity.peer, transport.endpoint, transport, "synthetic", model_port,
                staged_scope=self.stage))
        model = prepare_desktop_outbound(launch, workspace_db=self.path)
        self.desktop = stack.enter_context(closing(DesktopOutboundRuntime(
            launch, assistant=self.app, workbench=self.wb, local_model=model, desktop_port=0)))
        self.native = self.desktop.prepare_review(self.thread)
        self.assertIsNotNone(self.native)
        self.assertTrue(self.desktop.approve(self.native, confirmed=True))
        self.wait(lambda: service._seen is not None, "actual authenticated desktop poll")
        self.operation = str(uuid4())

    def wait(self, obtain, stage):
        until = monotonic() + 7
        while monotonic() < until:
            value = obtain()
            if value:
                return value
            Event().wait(.025)
        self.fail("did not observe " + stage)

    def post(self, action, data, *, cookie=None, marker="v1"):
        body = json.dumps(data, separators=(",", ":")).encode("ascii")
        header = (f"POST {action} HTTP/1.1\r\nHost: {HANDSET_HOST}:{self.phone.port}\r\n"
                  f"Origin: {self.phone.origin}\r\nSec-Fetch-Mode: same-origin\r\n"
                  "Sec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: empty\r\n"
                  f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                  f"Cookie: {cookie if cookie is not None else self.cookie}\r\n"
                  f"X-Dot-Mobile-Enrolled-Text: {marker}\r\nConnection: close\r\n\r\n")
        got = bytearray()
        with socket.create_connection(("127.0.0.1", self.phone.port), timeout=3) as raw:
            with self.phone.right.wrap_socket(raw, server_hostname=HANDSET_HOST) as tls:
                self.assertFalse(tls.session_reused)
                tls.sendall(header.encode("ascii") + body)
                while len(got) < 8192:
                    try:
                        part = tls.recv(1024)
                    except (ssl.SSLEOFError, ConnectionResetError):
                        break
                    if not part:
                        break
                    got.extend(part)
        return decode_complete(bytes(got))

    def history(self, thread=None):
        return [(row["role"], row["text"]) for row in self.app.history(thread or self.thread)]

    def durable(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT origin.operation_id,turn.thread_id FROM assistant_mobile_turn_origins origin JOIN assistant_turn_operations turn ON origin.operation_id=turn.id").fetchall()

    def prepared(self, *, drop=False):
        self.assertIsNone(self.post(_REPLY, {}))
        permit = self.relay.allow_send(self.scope, confirmed=True)
        self.assertIsNotNone(permit)
        selected = self.post(_REPLY, {})[1]
        self.assertEqual(selected["state"], "send_ready")
        packet = {"operation_id": self.operation, "text": _TEXT, "grant": selected["grant"]}
        if drop:
            original, lost = _PairingRelease.write_once, []
            def no_receipt(release, result, witness, **kwargs):
                if kwargs.get("text_permission") is permit:
                    lost.append(1)
                    release.connection.shutdown(socket.SHUT_RDWR)
                    return False
                return original(release, result, witness, **kwargs)
            with patch.object(_PairingRelease, "write_once", no_receipt):
                self.assertIsNone(self.post(_SEND, packet))
            self.assertEqual(lost, [1])
        else:
            self.assertEqual(self.post(_SEND, packet)[1], {"state": "pending", "operation_id": self.operation})
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.durable(), [])
        self.assertIsNotNone(self.relay.pending_review())
        return packet

    def test_one_exact_same_task_even_when_the_initial_phone_receipt_is_lost(self):
        packet = self.prepared(drop=True)
        named = {"operation_id": self.operation}
        pending = {"state": "pending", **named}
        self.assertEqual(self.post(_REPLY, named)[1], pending)
        self.assertIsNone(self.post(_SEND, packet))
        self.assertIsNone(self.post(_SEND, packet | {"operation_id": str(uuid4())}))
        self.assertIsNone(open_enrolled_text_channel(enabled=True, confirmed=True, owner=self.owner, local_model=self.desktop._model))
        self.assertFalse(self.coordinator.open_phone(confirmed=True, make_adapters=lambda *_: None))
        self.assertEqual(self.calls(), ())
        with closing(sqlite3.connect(self.phone.path.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT operation_id,prompt_digest,phase FROM mobile_enrolled_relay_offer"
                ).fetchall(), [(self.operation, sha256(_TEXT.encode("utf-8")).digest(), "prepared")])
        independent = self.control.prepare_review(operation_id=self.operation, prompt=_TEXT)
        self.assertIsNotNone(self.control.confirm(independent, confirmed=True,
                                                 allow_send=True, allow_original_reply=True))
        review = self.relay.pending_review()
        self.assertTrue(self.relay.queue(review, confirmed=True, allow_send=True, allow_original_reply=True))
        self.assertFalse(self.relay.queue(review, confirmed=True, allow_send=True, allow_original_reply=True))

        def observed():
            doc = self.post(_REPLY, named)
            return doc[1] if doc and doc[0] == 200 and doc[1]["state"] == "complete" else None
        complete = {"state": "complete", **named, "text": _ANSWER}
        self.assertEqual(self.wait(observed, "verified original reply from desktop publish"), complete)
        self.assertEqual(self.post(_REPLY, named)[1], complete)
        self.assertEqual(self.post(_REPLY, {})[1], {"state": "complete", **named})
        self.assertIsNone(self.post(_REPLY, {"operation_id": str(uuid4())}))
        self.assertIsNone(self.post(_SEND, packet))
        self.assertEqual(self.durable(), [(self.operation, self.thread)])
        self.assertEqual(self.history(), [("user", _OLD), ("user", _TEXT), ("assistant", _ANSWER)])
        self.assertEqual(self.history(self.other), [("user", _OTHER)])
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual([(x["role"], x["content"]) for x in self.calls()[0][1]["messages"]][1:],
                         [("user", _TEXT)])
        self.assertTrue(self.owner.revoke(self.scope, confirmed=True))
        self.assertIsNone(self.post(_REPLY, named))  # No live reply with an old scope.
        self.assertFalse(self.stage.live())
        self.assertIsNone(self.relay._job)
        self.assertIsNone(self.relay._operator._review)

    def test_withdraw_before_native_queue_leaves_no_desktop_task_or_provider(self):
        packet = self.prepared()
        shown = self.relay.pending_review()
        self.assertTrue(self.owner.revoke(self.scope, confirmed=True))
        self.assertFalse(self.stage.live())
        self.assertIsNone(self.relay._job)
        self.assertIsNone(self.relay._review_ticket)
        self.assertIsNone(self.relay._operator._review)
        self.assertFalse(self.relay.queue(shown, confirmed=True, allow_send=True, allow_original_reply=True))
        self.assertIsNone(self.post(_SEND, packet))
        self.assertEqual(self.history(), [("user", _OLD)])
        self.assertEqual(self.durable(), [])
        self.assertEqual(self.calls(), ())


    def test_revocation_after_saved_user_before_provider_http_does_not_send_or_release(self):
        self.prepared()
        review = self.relay.pending_review()
        independent = self.control.prepare_review(operation_id=self.operation, prompt=_TEXT)
        self.assertIsNotNone(self.control.confirm(independent, confirmed=True,
                                                 allow_send=True, allow_original_reply=True))
        provider = self.desktop._model
        actual = provider._request
        entered, release = Event(), Event()

        def park(prompts, on_dispatched, *, _operation_permit=None):
            entered.set()
            if not release.wait(4):
                raise RuntimeError("private provider test did not release")
            return actual(prompts, on_dispatched, _operation_permit=_operation_permit)

        with patch.object(provider, "_request", park):
            self.assertTrue(self.relay.queue(review, confirmed=True, allow_send=True, allow_original_reply=True))
            try:
                self.assertTrue(entered.wait(4), "real desktop did not reach authorized model request")
                self.assertEqual(self.durable(), [(self.operation, self.thread)])
                self.assertTrue(self.owner.revoke(self.scope, confirmed=True))
                self.assertFalse(self.stage.live())
            finally:
                release.set()
            self.assertTrue(self.desktop._stopped.wait(5))
        self.assertEqual(self.calls(), ())
        self.assertEqual(self.history(), [("user", _OLD), ("user", _TEXT)])
        self.assertIsNone(self.post(_REPLY, {"operation_id": self.operation}))

    def test_coordinator_revocation_retires_waiting_proposal_without_persisting_text(self):
        self.prepared()
        review = self.relay.pending_review()
        self.coordinator.revoke()
        self.assertFalse(self.stage.live())
        self.assertIsNone(self.relay._job)
        self.assertIsNone(self.relay._review_ticket)
        self.assertIsNone(self.relay._operator._review)
        self.assertFalse(self.relay.queue(review, confirmed=True, allow_send=True, allow_original_reply=True))
        self.assertIsNone(self.post(_REPLY, {"operation_id": self.operation}))
        self.assertEqual(self.durable(), [])
        self.assertEqual(self.calls(), ())


if __name__ == "__main__":
    unittest.main()
