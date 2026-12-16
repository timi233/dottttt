"""Socket-free contract: real desktop adapter/store; synthetic HTTP and model."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
import ssl
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_client import open_desktop_outbound_client
from mobile_outbound_https import _PATH, open_loopback_desktop_https
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from server import Workbench
from test_mobile_outbound_https import _DER, _Socket, _response, _URL


class CoordinatorAdapterContract(unittest.TestCase):
    def exchange(self, drop_publish_reply, revoke_before_ready=False):
        root = Path(self.enterContext(TemporaryDirectory()))
        db = root / "workspace.sqlite"
        app, work = AssistantStore(db), Workbench(db)
        self.addCleanup(app.close)
        self.addCleanup(work.close)
        thread = app.new_thread("原会话")["id"]
        other = app.new_thread("同名环境里的另一个会话")["id"]
        peer = DesktopOutboundPeer("site", "desktop", "phone", "session")
        pin = OutboundIdentityPin(peer, "workspace", _URL, sha256(_DER).hexdigest(), port=8443)
        deadline = monotonic() + 80.0
        channel = AuthenticatedChannel(peer, "workspace", _URL, deadline, _DER, port=8443)
        identity = bind_outbound_identity(enabled=True, expected=pin, channel=channel)
        self.assertIsNotNone(identity)
        self.addCleanup(identity.revoke)
        prompt, reply, operation = "合成手机问题", "合成电脑回答", str(uuid4())
        rights = Mock(side_effect=lambda op, text: (op, text) == (operation, prompt))
        self.enterContext(patch.object(ssl.SSLContext, "load_cert_chain"))
        self.enterContext(patch.object(ssl.SSLContext, "load_verify_locations"))
        adapter = open_loopback_desktop_https(
            enabled=True, identity=identity, channel=channel, port=8443, ca_pem="test",
            certfile="test.pem", keyfile="test.key",
            verify_delivery=lambda route, op, text: route.thread_id == thread and rights(op, text))
        model = LoopbackMobileTextProvider("synthetic", enabled=True)
        def answer(prompts, on_dispatched):
            self.assertEqual(prompts, (prompt,))
            if on_dispatched is not None:
                on_dispatched()
            return reply

        observed = Mock(side_effect=answer)
        self.enterContext(patch.object(model, "_request", observed))
        client = open_desktop_outbound_client(
            enabled=True, workspace="workspace", assistant=app, workbench=work,
            local_model=model, peer=identity.peer, thread_id=thread, transport=adapter)
        self.addCleanup(client.close)
        self.assertTrue(client.confirm(client.review, confirmed=True))
        route = client._active[1]
        scope = dict(workspace="workspace", deployment="site", desktop="desktop", device="phone",
                     session="session", thread_id=thread, generation=route.generation)
        desk, phone = object(), object()
        box = open_coordinator_mailbox(enabled=True, scope=scope, desktop=desk, phone=phone,
                                       expires=monotonic() + 30.0, authorize=rights)
        self.addCleanup(box.close)
        actions = []

        class Wire(_Socket):
            def __init__(self, *_):
                super().__init__(b"")

            def makefile(self, mode):
                head, data = self.sent.split(b"\r\n\r\n", 1)
                method, path, _ = head.split(b"\r\n", 1)[0].decode("ascii").split()
                self_test.assertEqual(method, "POST")
                self_test.assertTrue(path.startswith(_PATH))
                action = path[len(_PATH):]
                actions.append(action)
                if action == "ready" and revoke_before_ready:
                    box.close()
                    self_test.assertIsNone(box.desktop_exchange(desk, action, json.loads(data)))
                    return BytesIO(_response({"error": "denied"}, status=403))
                response = box.desktop_exchange(desk, action, json.loads(data))
                self_test.assertIsNotNone(response)
                if drop_publish_reply and action == "publish":
                    return BytesIO(b"")
                return BytesIO(_response(response))

        self_test = self
        # Socket is deliberately replaced; public or LAN traffic is impossible in this test.
        with (patch("socket.socket", side_effect=Wire),
              patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")),
              patch.object(ssl.SSLContext, "wrap_socket", autospec=True,
                           side_effect=lambda _, raw, **kwargs: raw)):
            self.assertEqual(box.submit(phone, operation, prompt), "waiting")
            result = client.run_once()
            self.assertIs(result, None if drop_publish_reply or revoke_before_ready else True)
            self.assertEqual(actions, ["poll", "ready"] if revoke_before_ready else ["poll", "ready", "publish"])
            observed.assert_called_once()
            if revoke_before_ready:
                self.assertIsNone(box.read(phone, operation))
                self.assertIsNone(box.reconnect(phone))
                return
            reconnected = box.reconnect(phone)
            self.assertIsNotNone(reconnected)
            self.assertIsNone(box.read(phone, operation))
            self.assertEqual(box.read(reconnected, operation), reply)
            self.assertTrue(box.acknowledge(reconnected, operation))
            self.assertEqual(box.submit(reconnected, operation, prompt), "acknowledged")
            with closing(AssistantStore(db)) as reopened:
                api = AssistantAPI(reopened)
                history = api.handle("GET", "/api/assistant/threads/" + thread)["messages"]
                self.assertEqual([(m["role"], m["text"]) for m in history],
                                 [("user", prompt), ("assistant", reply)])
                self.assertEqual(api.handle("GET", "/api/assistant/threads/" + other)["messages"], [])
            box.close()
            self.assertIsNone(box.read(reconnected, operation))
            observed.assert_called_once()

    def test_real_adapter_exact_exchange_and_reconnect(self):
        self.exchange(False)

    def test_revocation_in_ready_phase_never_sends_reply_bytes(self):
        self.exchange(False, revoke_before_ready=True)

    def test_lost_publish_response_does_not_resubmit_or_erase_phone_reply(self):
        self.exchange(True)


    @unittest.skipUnless(os.name == "posix", "coordinator registry currently requires POSIX")
    def test_real_memory_tls_desktop_handle_gates_exact_mailbox(self):
        from evidence.mobile.outbound_tls_preflight import _negotiate
        from evidence.mobile.test_outbound_transport_acceptance import _HOST, _certificates, _der
        from mobile_coordinator_device_proof import (
            DesktopCertificatePin, enroll_desktop_certificate, open_desktop_verifier,
            revoke_desktop_certificate,
        )

        self.assertEqual(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"], 0,
                         "coordinator TLS runtime must not preload ambient trust")
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        _certificates(root)
        keys = root / "registry"
        keys.mkdir(mode=0o700)
        labels = dict(deployment="site", desktop="desktop", workspace="workspace")
        pin = DesktopCertificatePin(**labels,
                                    client_sha256=sha256(_der(root / "desktop.pem")).hexdigest())
        self.assertTrue(enroll_desktop_certificate(directory=keys, expected=pin,
                                                   enabled=True, confirmed=True))
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.minimum_version = ssl.TLSVersion.TLSv1_3
        client.load_verify_locations(root / "server.pem")
        client.load_cert_chain(root / "desktop.pem", root / "desktop.key")
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.minimum_version = ssl.TLSVersion.TLSv1_3
        server.verify_mode = ssl.CERT_REQUIRED
        server.load_verify_locations(root / "client.pem")
        server.load_cert_chain(root / "primary.pem", root / "primary.key")
        self.assertTrue(server.cert_store_stats()["x509"] == 1
                        and server.get_ca_certs(binary_form=True) == [_der(root / "client.pem")],
                        "fixture must load exactly one dedicated client CA; use OpenSSL 3")
        for item in ("socket.socket", "socket.getaddrinfo", "ssl.SSLContext.load_default_certs"):
            self.enterContext(patch(item, side_effect=AssertionError("network or ambient trust")))
        verifier = open_desktop_verifier(enabled=True, directory=keys,
                                         expected=pin, tls_context=server)
        self.assertIsNotNone(verifier)
        scope = dict(**labels, device="phone", session="session",
                     thread_id=uuid4().hex, generation=uuid4().hex)
        phone, op = object(), str(uuid4())
        box = open_coordinator_mailbox(enabled=True, scope=scope, desktop=verifier.handle,
                                       phone=phone, expires=monotonic() + 30.0,
                                       authorize=lambda key, prompt: (key, prompt) == (op, "合成测试"))
        self.addCleanup(box.close)
        self.assertEqual(box.submit(phone, op, "合成测试"), "waiting")
        _, connection = _negotiate(client, server, _HOST)
        with verifier.admission(connection, **labels) as desk:
            self.assertIsNotNone(desk)
            offer = box.desktop_exchange(desk, "poll", {"scope": scope})
            self.assertEqual(offer["operation_id"], op)
        with verifier.admission(connection, **labels) as desk:
            self.assertIsNone(desk)
        self.assertTrue(revoke_desktop_certificate(directory=keys, expected=pin, confirmed=True))
        _, newer = _negotiate(client, server, _HOST)
        with verifier.admission(newer, **labels) as desk:
            self.assertIsNone(desk)
        box.revoke()  # Desktop credential revocation and phone grant retirement are distinct.
        self.assertIsNone(box.read(phone, op))


if __name__ == "__main__":
    unittest.main()
