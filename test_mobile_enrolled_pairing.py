"""Real TLS request phases and same-file pairing commit; no listener started."""
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
import shutil
import sqlite3
import ssl
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile.outbound_tls_preflight import _negotiate
from evidence.mobile.test_outbound_transport_acceptance import _HOST
import test_mobile_enrolled_phone_joined as fixture
from mobile_enrolled_pairing import ENROLLED_COOKIE, open_enrolled_pairing
from mobile_enrolled_phone_request import PhoneRequestAction, PhoneRequestPhase
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore, _digest


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "native test assets required")
class EnrolledPairing(unittest.TestCase):
    setUpClass = classmethod(fixture.JoinedSources.setUpClass.__func__)
    context = fixture.JoinedSources.context
    pair = fixture.JoinedSources.pair
    open = fixture.JoinedSources.open
    native_revoke = fixture.JoinedSources.native_revoke

    def setUp(self):
        fixture.JoinedSources.setUp(self)
        self.ordinary = self.sessions  # Deliberately retain stocked legacy pairing fixture.
        self.sessions = MobileSessionStore(self.pair_dir / "enrolled.sqlite", "private", now=lambda: self.clock[0])
        self.endpoint = TrustedMobileEndpoint(self.phone_pin.origin)
        self.args = dict(enabled=True, confirmed=True, endpoint=self.endpoint, phone_verifier=self.phone_verifier,
                         phone_listener=self.phone_listener, desktop_verifier=self.desktop_verifier,
                         sessions=self.sessions)
        self.pairer = open_enrolled_pairing(**self.args)
        self.assertIsNotNone(self.pairer)
        self.addCleanup(self.pairer.close)

        self.client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client.load_verify_locations(self.assets / "server.pem")
        self.client.load_cert_chain(self.assets / "desktop.pem", self.assets / "desktop.key", password=b"")

    def conn(self, context=None):
        return _negotiate(self.client, context or self.phone_context, _HOST)[1]

    def wire(self, action, secret, *, connection=None, endpoint=None, **fields):
        body = json.dumps({"invite" if action == CLAIM_ROUTE else "claim": secret}).encode("ascii")
        headers = {"host": self.endpoint.authority, "origin": self.endpoint.origin,
                   "content-type": "application/json", "content-length": str(len(body)),
                   "sec-fetch-mode": "same-origin", "sec-fetch-site": "same-origin", "sec-fetch-dest": "empty"}
        return self.pairer.reply(received_on=endpoint or self.endpoint, connection=connection or self.conn(),
                                 deadline=monotonic() + 4, method="POST", raw_target=action,
                                 headers=tuple(dict(headers, **fields).items()), body=body)

    def request(self, *, connection=None):
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertIsNotNone(invite)
        response = self.wire(CLAIM_ROUTE, invite.secret, connection=connection)
        self.assertEqual(200, response.status)
        return json.loads(response.body)

    def approve(self, req):
        shown = self.pairer.pending_comparison()
        self.assertIsNotNone(shown)
        self.assertEqual(req["code"], shown.code)
        self.assertFalse(self.pairer.approve(replace(shown), req["code"], confirmed=True))
        self.assertTrue(self.pairer.approve(shown, req["code"], confirmed=True))

    def binding(self):
        with closing(sqlite3.connect(self.sessions._path)) as db:
            return (db.execute("SELECT device_id,session_digest FROM mobile_enrolled_binding").fetchall(),
                    db.execute("SELECT device_id,session_digest FROM mobile_device").fetchall())

    def assert_unbound(self):
        self.assertEqual(([(None, None)], []), self.binding())
        self.assertIsNone(self.pairer.open_joined(confirmed=True))

    def test_real_claim_owner_redeem_bind_then_close(self):
        c = self.conn()
        request = self.request(connection=c)
        self.assertEqual(403, self.wire(REDEEM_ROUTE, request["claim"]).status)
        self.assert_unbound()
        self.approve(request)
        self.assertEqual(403, self.wire(REDEEM_ROUTE, request["claim"], connection=c).status)
        self.assertEqual(403, self.wire(REDEEM_ROUTE, request["claim"], connection=self.conn(self.context("client"))).status)
        result = self.wire(REDEEM_ROUTE, request["claim"])
        self.assertEqual(200, result.status)
        cookie = dict(result.headers)["Set-Cookie"]
        self.assertTrue(cookie.startswith(f"{ENROLLED_COOKIE}="))
        self.assertTrue(cookie.endswith("; Path=/; Secure; HttpOnly; SameSite=Strict"))
        secret = cookie.split(";", 1)[0].split("=", 1)[1]
        selected = self.pairer.selected_phone()
        self.assertIsNotNone(selected)
        row = [(selected.device_id, _digest("session", secret))]
        self.assertEqual((row, row), self.binding())
        self.assertNotIn(secret.encode(), self.sessions._path.read_bytes())
        self.assertIsNone(self.sessions.pending_pair())  # No stock pairing state populated.
        joined = self.pairer.open_joined(confirmed=True)
        self.assertIsNotNone(joined)
        with joined.activity() as live:
            self.assertTrue(live)
        for expected_secret, allow in ((self.paired.session_secret, False), (secret, True)):
            conn = self.conn()
            action = PhoneRequestAction.BOOTSTRAP
            proof = self.pairer._gate.capture_request(conn, action=action, deadline=monotonic() + 2)
            self.assertIsNotNone(proof)
            with self.pairer._gate.take_request(
                    proof, connection=conn, action=action, phase=PhoneRequestPhase.MUTATION,
                    principal=proof.principal, durable_guard=lambda witness: joined.guard(
                        witness, session_secret=expected_secret)) as verified:
                self.assertIs(verified, proof.principal if allow else None)
        self.assertEqual(403, self.wire(REDEEM_ROUTE, request["claim"]).status)
        self.assertTrue(self.pairer.close())
        self.assert_unbound()
        with joined.activity() as live:
            self.assertFalse(live)
        self.assertIsNone(open_enrolled_pairing(**self.args))

    def test_pairing_shutdown_cleans_exact_session_even_when_handset_registry_is_missing(self):
        req = self.request()
        self.approve(req)
        self.assertEqual(200, self.wire(REDEEM_ROUTE, req["claim"]).status)
        orphaned = self.phone_dir / "phone-enrollment.sqlite"
        orphaned.rename(orphaned.with_suffix(".closed"))
        self.assertTrue(self.pairer.close())
        self.assert_unbound()
        self.assertEqual(1, len(self.ordinary.devices()))

    def test_revoke_phone_after_claim_prevents_native_approval(self):
        req = self.request()
        shown = self.pairer.pending_comparison()
        self.assertTrue(self.native_revoke("phone"))
        self.assertFalse(self.pairer.approve(shown, req["code"], confirmed=True))
        self.assertEqual(403, self.wire(REDEEM_ROUTE, req["claim"]).status)
        self.assert_unbound()

    def test_separate_desktop_revoke_between_request_phases_preserves_no_session(self):
        req = self.request()
        self.approve(req)
        original = self.pairer._take
        calls = []

        @contextmanager
        def pause(connection, proof, phase):
            if phase is PhoneRequestPhase.FINALIZATION:
                calls.append(self.native_revoke("desktop"))
            with original(connection, proof, phase) as current:
                yield current

        with patch.object(self.pairer, "_take", pause):
            self.assertEqual(403, self.wire(REDEEM_ROUTE, req["claim"]).status)
        self.assertEqual([True], calls)
        self.assert_unbound()

    def test_binding_write_failure_rolls_back_even_after_session_insert(self):
        req = self.request()
        self.approve(req)
        with closing(sqlite3.connect(self.sessions._path, isolation_level=None)) as db:
            db.execute("""CREATE TRIGGER test_binding_failure BEFORE UPDATE ON mobile_enrolled_binding
                WHEN new.device_id IS NOT NULL BEGIN SELECT RAISE(ABORT,'fixture binding abort'); END""")
        failed = self.wire(REDEEM_ROUTE, req["claim"])
        self.assertEqual(403, failed.status)
        self.assertNotIn("Set-Cookie", dict(failed.headers))
        self.assert_unbound()
        with closing(sqlite3.connect(self.sessions._path, isolation_level=None)) as db:
            db.execute("DROP TRIGGER test_binding_failure")
        self.assertEqual(403, self.wire(REDEEM_ROUTE, req["claim"]).status)
        self.assert_unbound()

    def test_exact_envelope_default_off_negative_and_replacement(self):
        self.assertIsNone(open_enrolled_pairing(**dict(self.args, enabled=False)))
        self.assertIsNone(open_enrolled_pairing(**dict(self.args, sessions=self.ordinary)))
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertEqual(403, self.wire(CLAIM_ROUTE, invite.secret, origin="https://else.invalid").status)
        self.assertEqual(403, self.wire(CLAIM_ROUTE, invite.secret,
                                        endpoint=TrustedMobileEndpoint(self.endpoint.origin)).status)
        self.assertEqual(403, self.wire(CLAIM_ROUTE, invite.secret, cookie="stale=1").status)
        self.assertEqual(200, self.wire(CLAIM_ROUTE, invite.secret).status)
        stale = self.pairer.pending_comparison()
        new_invite = self.pairer.new_invitation(confirmed=True)
        self.assertFalse(self.pairer.approve(stale, stale.code, confirmed=True))
        self.clock[0] += new_invite.valid_for_seconds
        self.assertEqual(403, self.wire(CLAIM_ROUTE, new_invite.secret).status)
        self.assert_unbound()
