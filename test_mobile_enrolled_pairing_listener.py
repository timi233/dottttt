"""Kernel/TLS provisional pairing; synthetic assets, sealed namespace only."""
from contextlib import closing, contextmanager
import json
import shutil
from pathlib import Path
import socket
import sqlite3
import ssl
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from weakref import ref

import mobile_coordinator_device_proof as desktop
import mobile_enrolled_phone_identity as phone
from mobile_enrolled_pairing import ENROLLED_COOKIE, open_enrolled_pairing
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_request import PhoneRequestPhase as Phase
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore, _digest
import test_mobile_enrolled_phone_loopback as fixture
import test_mobile_enrolled_phone_joined as revocation_fixture


@unittest.skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and shutil.which("openssl"), "Linux TLS loopback proof")
class RealEnrolledPairing(unittest.TestCase):
    setUpClass = classmethod(fixture.FixedEnrolledSite.setUpClass.__func__)
    digest = fixture.FixedEnrolledSite.digest
    server = fixture.FixedEnrolledSite.server
    approve = fixture.FixedEnrolledSite.approve
    native_revoke = revocation_fixture.JoinedSources.native_revoke

    def setUp(self):
        fixture.FixedEnrolledSite.setUp(self)
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.desktop_dir, self.phone_dir, state = (root / n for n in ("desktop", "phone", "state"))
        for path in (self.desktop_dir, self.phone_dir, state):
            path.mkdir(mode=0o700)
        self.phone_pin = self.pin
        self.desktop_pin = desktop.DesktopCertificatePin(
            self.pin.deployment, self.pin.desktop, self.pin.workspace, self.digest("probe"))
        self.assertTrue(phone.enroll_phone_certificate(
            enabled=True, confirmed=True, expected=self.phone_pin, directory=self.phone_dir))
        self.assertTrue(desktop.enroll_desktop_certificate(
            enabled=True, confirmed=True, expected=self.desktop_pin, directory=self.desktop_dir))
        self.assertTrue(phone.bind_enrolled_phone_sni(
            enabled=True, confirmed=True, expected=self.phone_pin, tls_context=self.phone_tls))
        self.phone = self.approve()
        self.phone_verifier = phone.open_enrolled_phone_verifier(
            enabled=True, directory=self.phone_dir, listener=self.phone)
        self.desktop_verifier = desktop.open_desktop_verifier(
            enabled=True, directory=self.desktop_dir, expected=self.desktop_pin, tls_context=self.desk_tls)
        self.sessions = MobileSessionStore(state / "pairing.sqlite", self.pin.workspace)
        self.pairer = open_enrolled_pairing(
            enabled=True, confirmed=True, endpoint=self.endpoint, phone_verifier=self.phone_verifier,
            phone_listener=self.phone, desktop_verifier=self.desktop_verifier, sessions=self.sessions)
        self.assertIsNotNone(self.pairer)
        self.addCleanup(self.pairer.close)
        self.client = self.client_for("desktop")

    def open_listener(self, **overrides):
        return open_enrolled_pairing_listener(**(dict(
            enabled=True, confirmed=True, listener=self.listener, pairing=self.pairer, fixed_port=self.port,
            trusted_name_binding=(self.host, ("127.0.0.1",)), probe_tls=self.probe,
            expected_server_leaf_sha256=self.digest("primary"),
            expected_server_issuer_sha256=self.digest("server")) | overrides))

    def start(self):
        self.listener_handle = self.open_listener()
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def client_for(self, stem):
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.minimum_version = ssl.TLSVersion.TLSv1_3
        client.hostname_checks_common_name = False
        client.load_verify_locations(self.assets / "server.pem")
        client.load_cert_chain(self.assets / (stem + ".pem"), self.assets / (stem + ".key"), password=b"")
        return client

    def connection(self, client, name):
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)) as raw:
            raw.settimeout(4)
            raw.connect(("127.0.0.1", self.port))
            return client.wrap_socket(raw, server_hostname=name)

    def wire(self, action, secret, *, client=None, **overrides):
        body = json.dumps({"invite" if action == CLAIM_ROUTE else "claim": secret}).encode("ascii")
        fields = ({"Host": self.endpoint.authority, "Origin": self.endpoint.origin,
                   "Content-Type": "application/json", "Content-Length": str(len(body)),
                   "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "same-origin",
                   "Sec-Fetch-Dest": "empty", "Connection": "close"} | overrides)
        request = (f"POST {action} HTTP/1.1\r\n"
                   + "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode("ascii") + body
        response = bytearray()
        with closing(self.connection(client or self.client, self.host)) as conn:
            conn.sendall(request)
            while len(response) < 4096:
                got = conn.recv(4096 - len(response))
                if not got:
                    break
                response += got
        return bytes(response)

    def challenge(self):
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertIsNotNone(invite)
        response = self.wire(CLAIM_ROUTE, invite.secret)
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK\r\n"))
        return json.loads(response.partition(b"\r\n\r\n")[2])

    def approved(self):
        req = self.challenge()
        shown = self.pairer.pending_comparison()
        self.assertIsNotNone(shown)
        self.assertTrue(self.pairer.approve(shown, req["code"], confirmed=True))
        return req["claim"]

    def candidate(self):
        with closing(sqlite3.connect(self.sessions._path)) as db:
            return (db.execute("SELECT device_id,session_digest,pending_until FROM mobile_enrolled_binding").fetchone(),
                    db.execute("SELECT count(*) FROM mobile_device").fetchone()[0])

    def receipt(self, *, handoff, committed):
        observed = self.listener_handle.latest()
        self.assertIsNotNone(observed)
        self.assertEqual(observed.target, REDEEM_ROUTE)
        self.assertEqual((observed.handoff, observed.candidate_committed), (handoff, committed))

    def test_exact_sni_and_actual_provisional_response_never_installs_session(self):
        self.assertIsNone(self.open_listener(confirmed=False))
        self.assertIsNone(self.open_listener(trusted_name_binding=("other.invalid", ("127.0.0.1",))))
        sni = self.phone_tls.sni_callback
        self.phone_tls.sni_callback = None
        self.assertIsNone(self.open_listener())
        # The exact private callback *type* and selected DNS string are not
        # sufficient without a registered native binding for this context.
        original_pid = sni._pid
        self.phone_tls.sni_callback = phone._ExactPhoneSNI(ref(self.phone_tls), self.host, original_pid)
        self.assertIsNone(self.open_listener())
        self.phone_tls.sni_callback = sni
        self.start()
        self.assertIsNone(self.open_listener())
        unbound = self.client_for("desktop")
        unbound.check_hostname = False  # Thus failure must come from the selected server SNI policy.
        for wrong in (None, "other.invalid"):
            with self.subTest(wrong=wrong), self.assertRaises(ssl.SSLError):
                self.connection(unbound, wrong)
        invite = self.pairer.new_invitation(confirmed=True)
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, client=self.probe), b"")
        self.assertEqual(self.wire(CLAIM_ROUTE, invite.secret, Host="other.invalid"), b"")
        claim = self.approved()
        response = self.wire(REDEEM_ROUTE, claim)
        head, sep, body = response.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertTrue(sep)
        self.assertEqual(json.loads(body), {"state": "provisional"})
        cookie = next(line for line in head.splitlines() if line.startswith(b"Set-Cookie:"))
        self.assertIn(f"{ENROLLED_COOKIE}=".encode(), cookie)
        secret = cookie.split(b"=", 1)[1].split(b";", 1)[0].decode("ascii")
        binding, devices = self.candidate()
        self.assertTrue(binding[0])
        self.assertEqual(binding[1], _digest("session", secret))
        self.assertIsInstance(binding[2], int)
        self.assertEqual(devices, 0)
        self.assertIsNone(self.sessions.authorize_read(secret))
        self.assertIsNone(self.pairer.open_joined(confirmed=True))
        self.receipt(handoff="complete", committed=True)
        self.assertEqual(self.wire(REDEEM_ROUTE, claim), b"")
        self.assertTrue(self.listener_handle.close())
        self.assertEqual(self.candidate(), ((None, None, None), 0))

    def test_cross_process_phone_revoke_after_mutation_releases_no_bytes(self):
        self.start()
        claim = self.approved()
        original = self.pairer._take
        results = []

        @contextmanager
        def after_mutation(connection, proof, phase):
            if phase is Phase.FINALIZATION:
                results.append(self.native_revoke("phone"))
            with original(connection, proof, phase) as current:
                yield current

        with patch.object(self.pairer, "_take", after_mutation):
            self.assertEqual(self.wire(REDEEM_ROUTE, claim), b"")
        self.assertEqual(results, [True])
        self.receipt(handoff="not_attempted", committed=False)
        self.assertEqual(self.candidate(), ((None, None, None), 0))

    def test_sni_binding_removed_after_handshake_cannot_emit_pairing_cookie(self):
        self.start()
        claim = self.approved()
        original = self.pairer._take

        @contextmanager
        def drift(connection, proof, phase):
            if phase is Phase.FINALIZATION:
                self.phone_tls.sni_callback = None
            with original(connection, proof, phase) as current:
                yield current

        with patch.object(self.pairer, "_take", drift):
            self.assertEqual(self.wire(REDEEM_ROUTE, claim), b"")
        self.receipt(handoff="not_attempted", committed=False)
        self.assertEqual(self.candidate(), ((None, None, None), 0))

    def test_actual_shared_reader_makes_commit_fail_after_full_local_tls_handoff(self):
        self.start()
        claim = self.approved()
        original = self.pairer._take
        reads = []

        @contextmanager
        def keep_reading(connection, proof, phase):
            if phase is not Phase.FINALIZATION:
                with original(connection, proof, phase) as current:
                    yield current
                return
            with closing(sqlite3.connect(self.sessions._path, isolation_level=None, timeout=0)) as reader:
                self.assertEqual(reader.execute("PRAGMA journal_mode").fetchone(), ("delete",))
                reader.execute("BEGIN")
                reads.append(reader.execute("SELECT device_id FROM mobile_enrolled_binding").fetchone())
                with original(connection, proof, phase) as current:
                    yield current

        with patch.object(self.pairer, "_take", keep_reading):
            response = self.wire(REDEEM_ROUTE, claim)
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK\r\n"))
        self.assertTrue(response.endswith(b'{"state":"provisional"}'))
        self.assertEqual(reads, [(None,)])
        self.receipt(handoff="complete", committed=False)
        self.assertEqual(self.candidate(), ((None, None, None), 0))
        self.assertIsNone(self.pairer.open_joined(confirmed=True))
        self.assertEqual(self.wire(REDEEM_ROUTE, claim), b"")

    def test_short_actual_tls_write_does_not_commit_or_retry(self):
        self.start()
        claim = self.approved()
        real = ssl.SSLSocket.send
        calls = []

        def short(conn, data, *flags):
            if conn.server_side:
                calls.append((len(data), conn.gettimeout()))
                return real(conn, data[:25], *flags)
            return real(conn, data, *flags)

        with patch.object(ssl.SSLSocket, "send", short):
            response = self.wire(REDEEM_ROUTE, claim)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], 0.0)
        self.assertEqual(len(response), 25)
        self.assertNotIn(b"Set-Cookie", response)
        self.receipt(handoff="unconfirmed", committed=False)
        self.assertEqual(self.candidate(), ((None, None, None), 0))
        self.assertEqual(self.wire(REDEEM_ROUTE, claim), b"")
