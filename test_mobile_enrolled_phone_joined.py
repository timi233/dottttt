"""Compound durable check, disposable POSIX files and native fixture authorities."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import shutil
import sqlite3
import ssl
from subprocess import check_output
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import mobile_coordinator_device_proof as desktop
import mobile_enrolled_phone_identity as phone
from mobile_enrolled_phone_joined import open_enrolled_phone_joined
from mobile_sessions import MobileSessionStore


class InertJoined(unittest.TestCase):
    def test_default_off_no_files(self):
        with patch("mobile_enrolled_phone_joined.os.open", side_effect=AssertionError("opened a file")):
            self.assertIsNone(open_enrolled_phone_joined())
            self.assertIsNone(open_enrolled_phone_joined(enabled=True))
            self.assertIsNone(open_enrolled_phone_joined(enabled=1, confirmed=True))
            self.assertIsNone(open_enrolled_phone_joined(enabled=True, confirmed=True))


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "private POSIX SQLite/TLS fixture required")
class JoinedSources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("isolated runtime with independently pinned trust required")
        from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.assets)
        cls.scope = dict(deployment="one", desktop="desk", workspace="private")
        cls.phone_pin = phone.EnrolledPhonePin(
            **cls.scope, handset="selected", origin="https://phone.invalid:8444",
            client_sha256=sha256(_der(cls.assets / "desktop.pem")).hexdigest(),
            issuer_sha256=sha256(_der(cls.assets / "client.pem")).hexdigest())
        cls.desktop_pin = desktop.DesktopCertificatePin(
            **cls.scope, client_sha256=sha256(_der(cls.assets / "primary.pem")).hexdigest())
        cls.desktop_issuer = sha256(_der(cls.assets / "server.pem")).hexdigest()

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.phone_dir, self.desktop_dir, self.pair_dir = (self.root / n for n in ("phone", "desktop", "sessions"))
        for location in (self.phone_dir, self.desktop_dir, self.pair_dir):
            location.mkdir(mode=0o700)
        self.phone_context = self.context("client")
        self.phone_listener = phone.approve_enrolled_phone_listener(
            enabled=True, confirmed=True, expected=self.phone_pin, tls_context=self.phone_context,
            desktop_issuer_sha256=self.desktop_issuer)
        self.assertIsNotNone(self.phone_listener)
        self.assertTrue(phone.enroll_phone_certificate(enabled=True, confirmed=True, directory=self.phone_dir,
                                                        expected=self.phone_pin))
        self.assertTrue(desktop.enroll_desktop_certificate(enabled=True, confirmed=True, directory=self.desktop_dir,
                                                            expected=self.desktop_pin))
        self.phone_verifier = phone.open_enrolled_phone_verifier(
            enabled=True, directory=self.phone_dir, listener=self.phone_listener)
        self.desktop_verifier = desktop.open_desktop_verifier(
            enabled=True, directory=self.desktop_dir, expected=self.desktop_pin, tls_context=self.context("server"))
        self.assertIsNotNone(self.phone_verifier)
        self.assertIsNotNone(self.desktop_verifier)
        self.clock = [1000]
        self.sessions = MobileSessionStore(self.pair_dir / "pair.sqlite", "private", now=lambda: self.clock[0])
        self.paired = self.pair()
        self.fence = self.enterContext(self.open())
        self.assertIsNotNone(self.fence)

    def context(self, ca):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.num_tickets = 0
        ctx.load_cert_chain(self.assets / "primary.pem", self.assets / "primary.key", password=b"")
        ctx.load_verify_locations(self.assets / (ca + ".pem"))
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    def pair(self):
        claim = self.sessions.claim_invite(self.sessions.new_invite())
        pending = self.sessions.pending_pair()
        self.assertTrue(self.sessions.approve_pair(pending.pair_id, pending.comparison_code))
        result = self.sessions.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(result)
        return result

    def open(self, **opts):
        params = dict(enabled=True, confirmed=True, phone_verifier=self.phone_verifier,
                      phone_listener=self.phone_listener, desktop_verifier=self.desktop_verifier,
                      sessions=self.sessions, paired=self.paired)
        return open_enrolled_phone_joined(**{**params, **opts})

    def live(self):
        with self.fence.activity() as live:
            return live

    def native_revoke(self, side):
        # Explicit synthetic independent actor, no parent TLS/browser secrets.
        args = (str(self.phone_dir), self.phone_pin.deployment, self.phone_pin.desktop,
                self.phone_pin.workspace, self.phone_pin.handset, self.phone_pin.origin,
                self.phone_pin.client_sha256, self.phone_pin.issuer_sha256) if side == "phone" else (
            str(self.desktop_dir), self.desktop_pin.deployment, self.desktop_pin.desktop,
            self.desktop_pin.workspace, self.desktop_pin.client_sha256)
        code = """
import sys
path,*pin=sys.argv[2:]
if sys.argv[1]=='phone':
    from mobile_enrolled_phone_identity import EnrolledPhonePin as Pin, revoke_phone_certificate as revoke
else:
    from mobile_coordinator_device_proof import DesktopCertificatePin as Pin, revoke_desktop_certificate as revoke
print(int(revoke(directory=path, expected=Pin(*pin), confirmed=True)))
"""
        return bool(int(check_output([sys.executable, "-B", "-c", code, side, *args], timeout=4)))

    def test_exact_durable_binding_and_untrusted_metadata_is_not_request_authority(self):
        self.assertTrue(self.live())
        self.assertIsNone(self.open(paired=replace(self.paired, session_secret="a" * 43)))
        self.assertIsNone(self.open(paired=replace(self.paired, absolute_expires_at=self.paired.absolute_expires_at + 1)))
        self.assertIsNone(self.open(phone_listener=replace(self.phone_listener, _desktop_issuer_sha256="0" * 64)))
        with self.fence.guard(self.phone_verifier._handle, session_secret=self.paired.session_secret) as trusted:
            self.assertIs(trusted, False)
        self.assertTrue(self.live())
        another = self.pair()
        self.assertTrue(self.sessions.revoke(self.paired.device_id))
        self.assertIsNotNone(self.sessions.authorize_read(another.session_secret))
        self.assertFalse(self.live())  # Different live pairing cannot restore this exact binding.

    def test_handset_commit_drains_joined_take_in_separate_native_process(self):
        with self.fence.activity() as live:
            self.assertTrue(live)
            self.assertFalse(self.native_revoke("phone"))
        self.assertTrue(self.native_revoke("phone"))
        self.assertFalse(self.live())

    def test_desktop_commit_drains_joined_take_in_separate_native_process(self):
        with self.fence.activity() as live:
            self.assertTrue(live)
            self.assertFalse(self.native_revoke("desktop"))
        self.assertTrue(self.native_revoke("desktop"))
        self.assertFalse(self.live())

    def test_pairing_busy_and_reentrant_busy_fail_closed_without_waiting(self):
        # Authorized operator WAL is supported, but this joined native check
        # never changes journal mode or deadline for an ordinary pairing DB.
        with closing(sqlite3.connect(self.sessions._path, isolation_level=None, timeout=0)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("BEGIN IMMEDIATE")
            self.assertFalse(self.live())
            writer.rollback()
        with self.fence.activity() as live:
            self.assertTrue(live)
            self.assertFalse(self.live())
            with closing(sqlite3.connect(self.sessions._path, timeout=0)) as racing:
                with self.assertRaises(sqlite3.OperationalError):
                    racing.execute("DELETE FROM mobile_device")
        self.assertTrue(self.sessions.revoke(self.paired.device_id))
        self.assertFalse(self.live())

    def test_identical_replacement_and_symlink_are_not_the_pinned_source(self):
        old = self.phone_dir / "phone-enrollment.sqlite"
        moved = old.with_suffix(".old")
        old.rename(moved)
        shutil.copyfile(moved, old)
        old.chmod(0o600)
        self.assertFalse(self.live())
        old.unlink()
        old.symlink_to(moved)
        self.assertFalse(self.live())

    def test_trust_drift_clock_rollback_and_stop_do_not_grant(self):
        self.phone_context.verify_mode = ssl.CERT_OPTIONAL
        self.assertFalse(self.live())
        self.phone_context.verify_mode = ssl.CERT_REQUIRED
        self.assertTrue(self.live())
        self.clock[0] += 60
        self.assertTrue(self.live())
        self.clock[0] -= 20
        self.assertFalse(self.live())
        self.clock[0] += 20
        with self.fence.activity() as live:
            self.assertTrue(live)
            self.fence.close()
        self.assertFalse(self.live())

    def test_actual_request_gate_rejects_wrong_browser_cookie_and_retained_epoch(self):
        try:
            from mobile_enrolled_phone_request import (open_enrolled_phone_request_gate, PhoneRequestAction,
                                                        PhoneRequestPhase)
        except ImportError:
            self.skipTest("separately staged request-proof module not present")
        from evidence.mobile.outbound_tls_preflight import _negotiate
        from evidence.mobile.test_outbound_transport_acceptance import _HOST
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(self.assets / "server.pem")
        client.load_cert_chain(self.assets / "desktop.pem", self.assets / "desktop.key", password=b"")
        gate = open_enrolled_phone_request_gate(enabled=True, verifier=self.phone_verifier)
        self.addCleanup(gate.close)
        action = PhoneRequestAction.REPLY
        _, earlier = _negotiate(client, self.phone_context, _HOST)
        bad = gate.capture_request(earlier, action=action, deadline=monotonic() + 2)
        self.assertIsNotNone(bad)
        with gate.take_request(bad, connection=earlier, action=action, phase=PhoneRequestPhase.MUTATION,
                               principal=bad.principal,
                               durable_guard=lambda w: self.fence.guard(w, session_secret="a" * 43)) as allowed:
            self.assertIsNone(allowed)
        _, later = _negotiate(client, self.phone_context, _HOST)
        request = gate.capture_request(later, action=action, deadline=monotonic() + 2)
        self.assertIsNotNone(request)
        retained = []

        def scoped(witness):
            retained.append(witness)
            return self.fence.guard(witness, session_secret=self.paired.session_secret)

        with gate.take_request(request, connection=later, action=action, phase=PhoneRequestPhase.MUTATION,
                               principal=request.principal, durable_guard=scoped) as allowed:
            self.assertIs(allowed, request.principal)
        with self.fence.guard(retained[0], session_secret=self.paired.session_secret) as live:
            self.assertFalse(live)
        self.assertTrue(self.native_revoke("desktop"))
        with gate.take_request(request, connection=later, action=action, phase=PhoneRequestPhase.FINALIZATION,
                               principal=request.principal, durable_guard=scoped) as allowed:
            self.assertIsNone(allowed)
