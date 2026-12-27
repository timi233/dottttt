"""Prove the enrolled history intent remains unmounted on a real joined route.

Only disposable same-host TLS/SQLite in a sealed Linux loopback namespace.
An actual paired handset and separately authenticated desktop leg are
simulated programmatically. The local HTTP fixture is a recorder, not a
model. No browser, physical device, external network, or real account.
"""
from contextlib import ExitStack, closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import socket
import ssl
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore, OFFLINE
from evidence.mobile.run_enrolled_pairing_provisional_wire import HANDSET_HOST, decode_complete, fixture_certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _der
from mobile_coordinator_operator import _verify_loopback_server
from mobile_desktop_operation_permit import open_native_desktop_operation_control
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE
from mobile_enrolled_phone_request import PhoneRequestAction as Action
from mobile_enrolled_relay_text import open_enrolled_mailbox_text_channel
from mobile_enrolled_text import TEXT_HEADER
from mobile_outbound_https import open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_outbound_runtime import (DesktopOutboundLaunch, DesktopOutboundRuntime, prepare_desktop_outbound,
                                     select_local_outbound_workspace)
from mobile_readonly_protocol import REDEEM_ROUTE
from server import Workbench
from test_mobile_enrolled_mailbox import JoinedPairFixture
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


REVIEWED = ("SYNTHETIC_REVIEW_1 北门九点", "SYNTHETIC_REVIEW_2 青松")
EARLY = "SYNTHETIC_OLDER_THAN_WINDOW"
OTHER = "SYNTHETIC_OTHER_SAME_TITLE"
DECOY = "SYNTHETIC_UNTRACKED_TEXT"
PROMPT = "只处理当前合成问题"
_SEND, _REPLY = Action.ENROLLED_SEND.value, Action.ENROLLED_REPLY.value
_HISTORY_ROUTES = ("/api/mobile/history/bootstrap", "/api/mobile/history/read",
                   "/api/mobile/enrolled/history/bootstrap", "/api/mobile/enrolled/history/read")


@unittest.skipUnless(sys.platform == "linux" and shutil.which("openssl"),
                     "Linux enrolled transport and installed OpenSSL required")
class EnrolledHistoryTransportBlock(unittest.TestCase):
    def setUp(self):
        if not _isolated() or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            self.skipTest("isolated network namespace/dedicated roots required")
        self.stack = self.enterContext(ExitStack())
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="history-joined-"))).resolve()
        self.assets = self.root / "certs"
        self.assets.mkdir(mode=0o700)
        fixture_certs(self.assets)
        self.wire = JoinedPairFixture(self.stack, self.assets, self.root, "success")
        provisional = decode_complete(self.wire.post(REDEEM_ROUTE, self.wire.prepare()))
        self.assertEqual(provisional[1], {"state": "provisional", "attempt": self.wire.attempt})
        self.cookie = provisional[2][b"set-cookie"].split(b";", 1)[0].decode("ascii")
        confirm = decode_complete(self.wire.post(CONFIRM_ROUTE, {"attempt": self.wire.attempt}, cookie=self.cookie))
        self.assertEqual(confirm[:2], (200, {"state": "paired", "attempt": self.wire.attempt}))
        self.path = self.root / "app.sqlite"
        self.path.touch(mode=0o600)
        self.app = self.stack.enter_context(closing(AssistantStore(self.path)))
        self.work = self.stack.enter_context(closing(Workbench(self.path)))
        self.thread = self.app.new_thread("同名会话")["id"]
        self.other = self.app.new_thread("同名会话")["id"]
        api = AssistantAPI(self.app)
        for thread, text in ((self.other, OTHER), *[(self.thread, t) for t in (EARLY, *REVIEWED)]):
            turn = api.handle("POST", f"/api/assistant/threads/{thread}/turns",
                              {"id": str(uuid4()), "text": text})["turn"]
            self.assertEqual(turn["state"], "complete")
        # One provenance-unknown physical row makes the first old turn's
        # user message fall outside the six-row window, without padding.
        self.app.append(self.thread, "assistant", DECOY)
        self.app.save_memory("SYNTHETIC_GLOBAL_MEMORY")
        self.before = self.app.history(self.thread)
        self.before_other = self.app.history(self.other)
        self.owner = self.stack.enter_context(open_enrolled_conversation_owner(enabled=True, confirmed=True,
            listener=self.wire.handle, assistant=self.app, workbench=self.work))
        self.scope = self.owner.grant(self.owner.review(self.owner.phone(), self.thread), confirmed=True)
        self.assertIsNotNone(self.scope)
        self.coordinator = self.wire.coordinator
        self.pin = self.wire.pairing._desktop._pin
        self.ca = (self.assets / "server.pem").read_text(encoding="ascii")
        self.cert, self.key = self.assets / "desktop.pem", self.assets / "desktop.key"

    def phone(self, route, obj, marker, value="v1"):
        body = json.dumps(obj, separators=(",", ":")).encode("ascii")
        request = (f"POST {route} HTTP/1.1\r\nHost: {HANDSET_HOST}:{self.wire.port}\r\n"
                   f"Origin: {self.wire.origin}\r\nCookie: {self.cookie}\r\n"
                   "Sec-Fetch-Mode: same-origin\r\nSec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: empty\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                   f"{marker}: {value}\r\nConnection: close\r\n\r\n").encode("ascii") + body
        with socket.create_connection(("127.0.0.1", self.wire.port), timeout=3) as raw:
            with self.wire.right.wrap_socket(raw, server_hostname=HANDSET_HOST) as conn:
                self.assertTrue(conn.version() == "TLSv1.3" and not conn.session_reused)
                self.assertEqual(sha256(conn.getpeercert(binary_form=True)).digest(),
                                 sha256(_der(self.assets / "phone-server.pem")).digest())
                conn.sendall(request)
                packet = bytearray()
                while len(packet) < 8192:
                    try:
                        part = conn.recv(1024)
                    except (ssl.SSLEOFError, ConnectionResetError):
                        break
                    if not part:
                        break
                    packet.extend(part)
                self.assertLess(len(packet), 8192)
        return bytes(packet)

    def read_phone(self, route, obj, marker):
        result = decode_complete(self.phone(route, obj, marker))
        self.assertIsNotNone(result)
        self.assertEqual(result[0], 200)
        return result[1]

    def assert_no_history_routes(self):
        # Positive metadata control on the precise current enrolled session.
        self.assertEqual(self.read_phone(ENROLLED_BOOTSTRAP_ROUTE, {}, ENROLLED_BOOTSTRAP_HEADER),
                         {"state": "scope_ready", "thread_id": self.thread, "expires_at": self.scope.expires})
        # No history producer, not even a metadata/proof bootstrap, on either
        # real endpoint. Supplying a plausible marker is not a local intent.
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.minimum_version = ssl.TLSVersion.TLSv1_3
        tls.load_verify_locations(cadata=self.ca)
        tls.load_cert_chain(self.cert, self.key)
        host = f"{_HOST}:{self.coordinator.port}"
        for route in _HISTORY_ROUTES:
            # Exercise the now-existing direct protocol with its correct
            # canonical markers; the default relay must still refuse it.
            prefix = "x-dot-enrolled-history-" if "/enrolled/" in route else "x-dot-mobile-history-"
            marker, value = ((prefix + "bootstrap", "v1") if route.endswith("bootstrap")
                             else (prefix + "proof", "a" * 64))
            self.assertEqual(self.phone(route, {}, marker, value), b"")
            with socket.create_connection(("127.0.0.1", self.coordinator.port), timeout=3) as raw:
                with tls.wrap_socket(raw, server_hostname=_HOST) as conn:
                    self.assertTrue(conn.version() == "TLSv1.3" and not conn.session_reused)
                    self.assertEqual(sha256(conn.getpeercert(binary_form=True)).digest(),
                                     sha256(_der(self.assets / "primary.pem")).digest())
                    conn.sendall((f"POST {route} HTTP/1.1\r\nHost: {host}\r\n"
                                  "Content-Type: application/json\r\nContent-Length: 2\r\n"
                                  f"Accept: application/json\r\nConnection: close\r\n\r\n{{}}").encode("ascii"))
                    packet = bytearray()
                    while len(packet) < 8192:
                        try:
                            part = conn.recv(1024)
                        except (ssl.SSLEOFError, ConnectionResetError):
                            break
                        if not part:
                            break
                        packet.extend(part)
                    self.assertLess(len(packet), 8192)
                    refusal = decode_complete(bytes(packet))
                    # A transport may close rather than produce a body.
                    self.assertTrue(not packet or refusal is not None and
                                    refusal[:2] == (403, {"status": "denied"}))

    def activate_relay(self, provider_port):
        peer = DesktopOutboundPeer(self.pin.deployment, self.pin.desktop, self.scope.phone.device_id, uuid4().hex)
        labels = dict(zip(("deployment", "desktop", "device", "session", "workspace", "thread_id"),
                          (peer.deployment, peer.desktop, peer.device, peer.session, self.pin.workspace, self.thread)))
        relay = open_enrolled_mailbox_text_channel(enabled=True, confirmed=True, owner=self.owner,
            coordinator=self.coordinator, peer=peer, scope=self.scope)
        self.assertIsNotNone(relay)
        self.stack.callback(relay.close)
        port = self.coordinator.port
        pin = OutboundIdentityPin(peer, self.pin.workspace, "https://" + _HOST,
                                  sha256(_der(self.assets / "primary.pem")).hexdigest(), port=port)
        der = _verify_loopback_server(pin, _HOST, self.ca, self.cert, self.key)
        channel = AuthenticatedChannel(replace(peer), pin.workspace, "https://" + _HOST, monotonic() + 90, der, port=port)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.assertIsNotNone(identity)
        self.stack.callback(identity.revoke)
        stage = relay.stage(expires=monotonic() + 45, confirmed=True)
        self.assertIsNotNone(stage)
        control = open_native_desktop_operation_control(enabled=True, confirmed=True, scope=labels,
            origin=self.coordinator.desktop_origin, expires=monotonic() + 65, local_stage=stage)
        self.assertIsNotNone(control)
        transport = open_loopback_desktop_https(enabled=True, identity=identity, channel=channel, port=port,
            ca_pem=self.ca, certfile=self.cert, keyfile=self.key, operation_control=control)
        self.stack.callback(transport.close)
        launch = select_local_outbound_workspace(enabled=True, db=self.path, thread_id=self.thread,
            confirmed_thread_id=self.thread, launch=DesktopOutboundLaunch(
                pin.workspace, identity.peer, transport.endpoint, transport, "synthetic", provider_port,
                staged_scope=stage))
        desktop = self.stack.enter_context(closing(DesktopOutboundRuntime(launch, assistant=self.app,
            workbench=self.work, local_model=prepare_desktop_outbound(launch, workspace_db=self.path),
            desktop_port=0)))
        native = desktop.prepare_review(self.thread)
        self.assertTrue(desktop.approve(native, confirmed=True))
        self.wait(lambda: self.coordinator._seen is not None, "real authenticated desktop poll")
        return relay, control

    def wait(self, action, label):
        end = monotonic() + 7
        while monotonic() < end:
            observed = action()
            if observed:
                return observed
            sleep(.025)
        self.fail("missing " + label)

    def test_native_preview_grant_does_not_open_remote_history_or_widen_relay(self):
        self.assert_no_history_routes()
        self.assertEqual(self.phone(_REPLY, {}, TEXT_HEADER), b"")
        shown = self.owner.history_review(self.scope)
        self.assertIsNotNone(shown)
        expected = [("assistant", OFFLINE)]
        expected.extend((role, text) for line in REVIEWED for role, text in (("user", line), ("assistant", OFFLINE)))
        self.assertEqual([(line.role, line.text) for line in shown.messages], expected)
        grant = self.owner.grant_history(shown, confirmed=True)
        self.assertIsNotNone(grant)
        self.assertTrue(self.owner.history_current(grant))
        self.assertEqual(self.phone(_REPLY, {}, TEXT_HEADER), b"")
        self.assert_no_history_routes()
        self.assertEqual(self.app.history(self.thread), self.before)

        # Observe the actual coordinator's decoded desktop messages and
        # responses. The recorder returns original results unchanged.
        exchanges = []
        original = self.coordinator._desktop

        def observe(*args, **kwargs):
            result = original(*args, **kwargs)
            exchanges.append(json.dumps((args[1], args[2], result), ensure_ascii=False))
            return result

        with patch.object(self.coordinator, "_desktop", observe), \
                _synthetic_provider(lambda _: 200) as (port, captured):
            relay, control = self.activate_relay(port)
            self.assertFalse(self.owner.history_current(grant))
            self.assertIsNone(self.owner.history_review(self.scope))
            self.assertEqual(self.phone(_REPLY, {}, TEXT_HEADER), b"")
            self.assert_no_history_routes()
            self.assertIsNotNone(relay.allow_send(self.scope, confirmed=True))
            selected = self.read_phone(_REPLY, {}, TEXT_HEADER)
            self.assertEqual(selected["state"], "send_ready")
            operation = str(uuid4())
            packet = {"operation_id": operation, "text": PROMPT, "grant": selected["grant"]}
            self.assertEqual(self.read_phone(_SEND, packet, TEXT_HEADER),
                             {"state": "pending", "operation_id": operation})
            self.assertEqual(captured(), ())
            independent = control.prepare_review(operation_id=operation, prompt=PROMPT)
            self.assertIsNotNone(control.confirm(independent, confirmed=True,
                                                 allow_send=True, allow_original_reply=True))
            self.assertTrue(relay.queue(relay.pending_review(), confirmed=True,
                                        allow_send=True, allow_original_reply=True))
            def current_reply():
                response = decode_complete(self.phone(_REPLY, {"operation_id": operation}, TEXT_HEADER))
                # A named read may be refused while the desktop holds its
                # commit fence. Only the original operation is polled; the
                # deadline above is unchanged and SEND is never repeated.
                if response is None:
                    return None
                self.assertEqual(response[0], 200)
                doc = response[1]
                self.assertEqual(doc["operation_id"], operation)
                return doc if doc.get("state") == "complete" else None
            self.assertEqual(self.wait(current_reply, "exact original reply"),
                             {"state": "complete", "operation_id": operation, "text": _ANSWER})
            self.assertEqual(self.read_phone(_REPLY, {}, TEXT_HEADER),
                             {"state": "complete", "operation_id": operation})
            calls = captured()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1]["messages"][1:], [{"role": "user", "content": PROMPT}])
            self.assertTrue(any(PROMPT in exchange for exchange in exchanges))
            self.assert_no_history_routes()
            for sentinel in (*REVIEWED, EARLY, OTHER, DECOY, "SYNTHETIC_GLOBAL_MEMORY"):
                self.assertFalse(any(sentinel in exchange for exchange in exchanges))
            self.assertEqual(self.app.history(self.thread)[:-2], self.before)
            self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.thread)[-2:]],
                             [("user", PROMPT), ("assistant", _ANSWER)])
            self.assertEqual(self.app.history(self.other), self.before_other)
            self.assertTrue(self.owner.revoke(self.scope, confirmed=True))
            self.assertEqual(self.phone(_REPLY, {"operation_id": operation}, TEXT_HEADER), b"")
            self.assertFalse(self.owner.history_current(grant))


if __name__ == "__main__":
    unittest.main()
