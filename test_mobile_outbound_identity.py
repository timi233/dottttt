"""Synthetic, in-process scope tests. No network, credential, real TLS or phone."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_outbound_client import VerifiedDelivery, _ApprovedRoute, open_desktop_outbound_client
from mobile_outbound_identity import AuthenticatedChannel, OutboundIdentityPin, bind_outbound_identity
from mobile_outbound_owner import DesktopOutboundPeer
from server import Workbench


_DER = b"synthetic peer cert placeholder"
_OTHER = b"rotated fixture cert placeholder"


class OutboundIdentityTests(unittest.TestCase):
    def setUp(self):
        self.now = monotonic()
        self.enterContext(patch("mobile_outbound_identity.monotonic", lambda: self.now))
        peer = DesktopOutboundPeer("test-deployment", "desk-A", "phone-B", "session-A")
        self.pin = OutboundIdentityPin(peer, "work-A", "https://link.example.invalid", sha256(_DER).hexdigest(), port=8443)
        self.channel = AuthenticatedChannel(replace(peer), self.pin.workspace, self.pin.coordinator,
                                            self.now + 150.0, _DER, port=8443)

    def bind(self, **kwargs):
        return bind_outbound_identity(**(dict(enabled=True, expected=self.pin, channel=self.channel) | kwargs))

    def route(self, identity):
        return _ApprovedRoute(identity.peer, identity.workspace, uuid4().hex, uuid4().hex, self.now + 120.0)

    def test_default_off_no_implicit_authentication_or_disclosure(self):
        self.assertIsNone(bind_outbound_identity(expected=self.pin, channel=self.channel))
        self.assertIsNone(self.bind(enabled=1))
        self.assertIsNone(self.bind(expected=None))
        self.assertIsNone(self.bind(channel={"peer": self.pin.peer}))
        bound = self.bind()
        self.assertIsNot(bound.peer, self.pin.peer)
        self.assertIsNot(bound.peer, self.channel.peer)
        self.assertFalse(bound.current(replace(self.channel)))
        self.assertTrue(bound.current(self.channel))
        for obj in (bound, bound.peer, self.pin, self.channel):
            for private in ("desk-A", "phone-B", "session-A", self.pin.server_sha256,
                            self.pin.coordinator, self.channel.server_der.decode()):
                self.assertNotIn(private, repr(obj))

    def test_distinct_mismatch_on_each_scope_dimension(self):
        for name in ("deployment", "desktop", "device", "session"):
            with self.subTest(label=name):
                peer = replace(self.channel.peer, **{name: "different"})
                self.assertIsNone(self.bind(channel=replace(self.channel, peer=peer)))
        self.assertIsNone(self.bind(channel=replace(self.channel, workspace="work-B")))
        self.assertIsNone(self.bind(channel=replace(self.channel, coordinator="https://else.invalid")))
        self.assertIsNone(self.bind(channel=replace(self.channel, server_der=_OTHER)))
        self.assertIsNone(self.bind(channel=replace(self.channel, port=9443)))

    def test_matching_malformed_or_ambiguous_labels_never_bind(self):
        for origin in (
                "https://127.0.0.1", "https://999.999", "https://host.123", "http://link.example.invalid", "https://link.example.invalid/path",
                "https://name@link.example.invalid", "https://link.example.invalid:443",
                "https://LINK.example.invalid", "https://link.example.invalid.", "https://link.example.invalid\n"):
            self.assertIsNone(self.bind(expected=replace(self.pin, coordinator=origin),
                                        channel=replace(self.channel, coordinator=origin)))
        for invalid_port in (None, True, 0, -1, 65536, 8443.0, "8443"):
            self.assertIsNone(self.bind(expected=replace(self.pin, port=invalid_port),
                                        channel=replace(self.channel, port=invalid_port)))
        for invalid in ("", True, "x" * 81, "x\x00", "a/b", "a b", "a\n", "同形"):
            peer = replace(self.pin.peer, device=invalid)
            self.assertIsNone(self.bind(expected=replace(self.pin, peer=peer), channel=replace(self.channel, peer=peer)))
        for der in (b"", b"x" * 65537, bytearray(_DER)):
            self.assertIsNone(self.bind(expected=replace(self.pin, server_sha256=sha256(der).hexdigest()),
                                        channel=replace(self.channel, server_der=der)))
        for digest in (self.pin.server_sha256.upper(), "", "g" * 64, self.pin.server_sha256 + "\n", True):
            self.assertIsNone(self.bind(expected=replace(self.pin, server_sha256=digest)))

    def test_deadline_is_bounded_local_and_irreversible(self):
        for value in (True, None, 42, self.now, self.now + 300.01, float("nan"), float("inf")):
            self.assertIsNone(self.bind(channel=replace(self.channel, expires=value)))
        identity = self.bind()
        self.now = identity.expires
        self.assertFalse(identity.current(self.channel))
        self.now -= 10
        self.assertFalse(identity.live())
        self.assertIsNone(self.bind())

    def test_channel_already_disconnected_or_revoked_cannot_be_reclaimed(self):
        disconnected = replace(self.channel)
        disconnected.disconnect()
        self.assertIsNone(self.bind(channel=disconnected))
        identity = self.bind()
        self.channel.disconnect()
        self.assertFalse(identity.live())
        self.assertFalse(identity.check(self.route(identity), _DER))
        identity.revoke()
        self.assertIsNone(self.bind())

    def test_concurrent_claim_has_one_owner(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.bind(), range(32)))
        self.assertEqual(sum(value is not None for value in results), 1)

    def test_first_check_needs_native_peer_and_exact_server(self):
        for field in ({"workspace": "work-B"}, {"peer": self.pin.peer}, {"peer": self.channel.peer},
                      {"thread_id": "bad"}, {"generation": ""}, {"expires": float("inf")}, {"expires": self.now}):
            bound = self.bind(channel=replace(self.channel))
            route = self.route(bound)
            self.assertFalse(bound.check(replace(route, **field), _DER))
            self.assertFalse(bound.check(route, _DER))
        bound = self.bind()
        route = self.route(bound)
        self.assertFalse(bound.check(route, _OTHER))
        self.assertFalse(bound.check(route, _DER))

    def test_handoff_requires_exact_checked_route_and_live_certificate(self):
        for fault in ("no-check", "copy", "different-server", "expired", "revoked"):
            identity = self.bind(channel=replace(self.channel))
            route = self.route(identity)
            if fault != "no-check":
                self.assertTrue(identity.check(route, _DER))
            if fault == "expired":
                self.now = route.expires
            if fault == "revoked":
                identity.revoke()
            with identity.handoff(replace(route) if fault == "copy" else route,
                                  _OTHER if fault == "different-server" else _DER) as allowed:
                self.assertFalse(allowed)
            self.assertFalse(identity.live())

    def test_rotation_changes_session_cert_and_peer_without_transfer_of_route(self):
        old = self.bind()
        route = self.route(old)
        self.assertTrue(old.check(route, _DER))
        peer = replace(self.pin.peer, session="session-C")
        pin = replace(self.pin, peer=peer, server_sha256=sha256(_OTHER).hexdigest())
        channel = replace(self.channel, peer=replace(peer), server_der=_OTHER)
        new = old.rotate(expected=pin, channel=channel)
        self.assertIsNotNone(new)
        self.assertIsNone(old.rotate(expected=pin, channel=replace(channel)))
        self.assertFalse(old.check(route, _DER))
        self.assertIsNot(new.peer, old.peer)
        with old.handoff(route, _DER) as allowed:
            self.assertFalse(allowed)
        self.assertTrue(new.check(self.route(new), _OTHER))
        self.assertFalse(new.check(route, _OTHER))

    def test_rotation_cannot_move_to_another_authority_with_the_same_leaf(self):
        old = self.bind()
        self.assertEqual(old.port, 8443)
        peer = replace(self.pin.peer, session="session-new")
        expected = replace(self.pin, peer=peer, port=9443)
        channel = replace(self.channel, peer=replace(peer), port=9443)
        self.assertIsNone(old.rotate(expected=expected, channel=channel))
        self.assertFalse(old.live())
        # A different, explicitly approved authority can start independently.
        new = self.bind(expected=expected, channel=channel)
        self.assertIsNotNone(new)
        self.assertEqual(new.port, 9443)

    def test_failed_rotation_or_cross_device_never_leaves_old_live(self):
        for peer in (self.pin.peer, replace(self.pin.peer, device="other", session="new")):
            old = self.bind(channel=replace(self.channel))
            self.assertIsNone(old.rotate(expected=replace(self.pin, peer=peer), channel=replace(self.channel, peer=peer)))
            self.assertFalse(old.live())

    def test_revocation_drains_admitted_local_handoff_without_blocking_ui_retire(self):
        identity = self.bind()
        route = self.route(identity)
        self.assertTrue(identity.check(route, _DER))
        entered, release = Event(), Event()

        def take():
            with identity.handoff(route, _DER) as allowed:
                if allowed:
                    entered.set()
                    return release.wait(5)

        with ThreadPoolExecutor(max_workers=3) as pool:
            in_flight = pool.submit(take)
            try:
                self.assertTrue(entered.wait(2))
                pool.submit(identity.retire).result(timeout=1)
                self.assertFalse(identity.live())
                drained = pool.submit(identity.revoke)
                self.assertFalse(drained.done())
            finally:
                release.set()
            self.assertTrue(in_flight.result(timeout=2))
            drained.result(timeout=2)
        with identity.handoff(route, _DER) as allowed:
            self.assertFalse(allowed)

    def test_native_owner_approval_is_separate_and_lost_session_blocks_saved_reply(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "workspace.sqlite"
        work, app = Workbench(db), AssistantStore(db)
        self.addCleanup(work.close)
        self.addCleanup(app.close)
        thread = app.new_thread("合成会话")["id"]
        model = LoopbackMobileTextProvider("synthetic", enabled=True)
        calls, replies = [], []
        identity = self.bind()

        def synthetic(prompts, dispatched):
            calls.append(prompts)
            if dispatched is not None:
                dispatched()
            return "本机合成回复"

        class Adapter:
            def poll_verified(self, route):
                if not identity.check(route, _DER):
                    raise ConnectionError
                return VerifiedDelivery(route, str(uuid4()), "合成消息", monotonic() + 5.0)

            def publish(self, route, operation, take_reply):
                if replies:
                    identity.revoke()
                with identity.handoff(route, _DER) as allowed:
                    if allowed:
                        replies.append(take_reply(route, operation))
                    return allowed

        self.enterContext(patch.object(model, "_request", synthetic))
        client = open_desktop_outbound_client(enabled=True, workspace=identity.workspace, assistant=app,
                                              workbench=work, local_model=model, peer=identity.peer,
                                              thread_id=thread, transport=Adapter())
        self.addCleanup(client.close)
        self.assertIsNone(client.run_once())
        self.assertEqual(calls, [])
        self.assertTrue(client.confirm(client.review, confirmed=True))
        self.assertTrue(client.run_once())
        self.assertIsNone(client.run_once())
        self.assertIsNone(client.run_once())
        self.assertEqual(calls, [("合成消息",), ("合成消息",)])
        self.assertEqual(replies, ["本机合成回复"])
        history = AssistantAPI(app).handle("GET", "/api/assistant/threads/" + thread)
        self.assertEqual([m["text"] for m in history["messages"]], ["合成消息", "本机合成回复"] * 2)


if __name__ == "__main__":
    unittest.main()
