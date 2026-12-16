"""Real MemoryBIO mTLS with disposable synthetic role credentials only."""
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mobile_enrolled_phone_identity as phone


_PIN = phone.EnrolledPhonePin("pilot", "desk", "work", "selected-phone",
                             "https://coordinator.invalid:8443", "a" * 64, "b" * 64)


class InertPhoneEnrollment(unittest.TestCase):
    def test_disabled_unconfirmed_or_external_shapes_do_not_open_any_file(self):
        with patch.object(phone, "_connect", side_effect=AssertionError("unexpected enrollment access")):
            self.assertFalse(phone.enroll_phone_certificate())
            self.assertFalse(phone.enroll_phone_certificate(enabled=True, expected=_PIN))
            self.assertFalse(phone.enroll_phone_certificate(enabled=1, confirmed=True, expected=_PIN))
            self.assertFalse(phone.enroll_phone_certificate(enabled=True, confirmed=True, expected={}))
            self.assertFalse(phone.revoke_phone_certificate(expected=_PIN))
            self.assertIsNone(phone.approve_enrolled_phone_listener(expected=_PIN))
            self.assertIsNone(phone.open_enrolled_phone_verifier())
            self.assertIsNone(phone.open_enrolled_phone_verifier(enabled=True, listener={"verified": True}))
            self.assertFalse(phone.enroll_phone_certificate(
                enabled=True, confirmed=True, expected=replace(_PIN, origin="https://example.invalid:443")))
        self.assertNotIn(_PIN.client_sha256, repr(_PIN))


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "private POSIX/TLS 1.3 test runtime and OpenSSL CLI required")
class MemoryTLSHandset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("ambient trust injection; do not bypass")
        if not subprocess.check_output(["openssl", "version"], timeout=4).startswith(b"OpenSSL "):
            raise unittest.SkipTest("OpenSSL CLI required to create disposable test fixtures")
        from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
        cls.certs = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.certs)
        # Reissue a second leaf using the same synthetic handset subject/key
        # and issuer; a successful mTLS chain by itself must not authorize it.
        (cls.certs / "other.ext").write_text(
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=clientAuth\n", encoding="ascii")
        for args in (("req", "-new", "-key", "desktop.key", "-subj", "/CN=desktop", "-out", "phone-other.csr"),
                     ("x509", "-req", "-in", "phone-other.csr", "-CA", "client.pem", "-CAkey", "client.key",
                      "-set_serial", "303", "-days", "1", "-extfile", "other.ext", "-out", "phone-other.pem")):
            subprocess.run(["openssl", *args], cwd=cls.certs, check=True, timeout=7,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.pin = replace(_PIN, client_sha256=sha256(_der(cls.certs / "desktop.pem")).hexdigest(),
                          issuer_sha256=sha256(_der(cls.certs / "client.pem")).hexdigest())
        cls.other_issuer = sha256(_der(cls.certs / "server.pem")).hexdigest()

    def setUp(self):
        for api in ("socket.socket", "socket.getaddrinfo", "ssl.SSLContext.load_default_certs"):
            self.enterContext(patch(api, side_effect=AssertionError("network or ambient trust")))
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.tls = self.server()
        self.listener = self.approve()
        self.assertIsNotNone(self.listener)
        self.assertIsNone(self.open())
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(self.enroll())
        self.verifier = self.open()
        self.assertIsNotNone(self.verifier)

    def server(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.verify_mode = ssl.CERT_REQUIRED
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.num_tickets = 0
        context.load_cert_chain(self.certs / "primary.pem", self.certs / "primary.key", password=b"")
        context.load_verify_locations(self.certs / "client.pem")
        return context

    def approve(self, **changes):
        opts = dict(enabled=True, confirmed=True, expected=self.pin, tls_context=self.tls,
                    desktop_issuer_sha256=self.other_issuer)
        return phone.approve_enrolled_phone_listener(**{**opts, **changes})

    def enroll(self):
        return phone.enroll_phone_certificate(directory=self.directory, expected=self.pin,
                                              confirmed=True, enabled=True)

    def open(self, listener=None):
        return phone.open_enrolled_phone_verifier(enabled=True, directory=self.directory,
                                                  listener=self.listener if listener is None else listener)

    def peers(self, *, leaf="desktop", server=None):
        from evidence.mobile.outbound_tls_preflight import _negotiate
        from evidence.mobile.test_outbound_transport_acceptance import _HOST
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(self.certs / "server.pem")
        if leaf:
            client.load_cert_chain(self.certs / (leaf + ".pem"), self.certs / "desktop.key", password=b"")
        return _negotiate(client, server if server is not None else self.tls, _HOST)

    def found(self, sock, *, verifier=None, same=None):
        with (self.verifier if verifier is None else verifier).admission(sock, same_principal=same) as handle:
            return handle

    def test_fresh_reconnects_match_exact_native_principal_but_retained_handle_alone_does_not(self):
        _, initial = self.peers()
        subject = self.found(initial)
        self.assertIs(type(subject), phone.EnrolledPhonePrincipal)
        self.assertEqual((subject.handset, subject.workspace, subject.origin),
                         (self.pin.handset, self.pin.workspace, self.pin.origin))
        self.assertIsNone(self.found(initial, same=subject))
        self.assertIsNone(self.found(initial, verifier=self.open()))
        self.assertIsNone(self.found(subject))
        self.assertIsNone(self.found(-1))
        self.assertIsNone(self.found({"certificate": "verified", "handset": self.pin.handset}))
        self.assertIsNone(self.found(self.peers()[1], same=replace(subject)))
        self.assertIsNone(self.found(self.peers()[1], same=subject.handset))
        self.assertIs(self.found(self.peers()[1], same=subject), subject)
        # App sessions cannot silently carry their old local binding into a
        # different verifier/build; deliberate lifecycle rebind required.
        self.assertIsNone(self.found(self.peers()[1], verifier=self.open(), same=subject))

    def test_no_certificate_another_valid_leaf_wrong_context_and_client_side_refused(self):
        with self.assertRaises(ssl.SSLError):
            self.peers(leaf=None)
        self.assertIsNone(self.found(self.peers(leaf="phone-other")[1]))
        self.assertIsNone(self.found(self.peers(server=self.server())[1]))
        self.assertIsNone(self.found(self.peers()[0]))
        self.assertIsNone(self.found(self.tls.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_side=True)))
        self.assertIsNone(self.found(self.peers()[1].getpeercert(binary_form=True)))

    def test_requires_independently_confirmed_listener_separate_ca_and_exact_scope(self):
        self.assertIsNone(self.approve(confirmed=1))
        self.assertIsNone(self.approve(desktop_issuer_sha256=self.pin.issuer_sha256))
        self.assertIsNone(self.approve(desktop_issuer_sha256=None))
        self.assertIsNone(self.approve(expected=replace(self.pin, issuer_sha256="c" * 64)))
        other_ctx = self.server()
        other_ctx.num_tickets = 1
        self.assertIsNone(self.approve(tls_context=other_ctx))
        other_ctx.num_tickets = 0
        other_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self.assertIsNone(self.approve(tls_context=other_ctx))
        for field in ("deployment", "desktop", "workspace", "handset", "origin", "client_sha256"):
            value = {"origin": "https://other.invalid", "client_sha256": "1" * 64}.get(field, "another")
            other = self.approve(expected=replace(self.pin, **{field: value}))
            self.assertIsNotNone(other)
            self.assertIsNone(self.open(other))
        self.assertFalse(self.enroll())

    def test_context_trust_drift_or_certificate_expiry_fails_closed(self):
        previous = self.peers()[1]
        with patch.object(phone, "time", return_value=ssl.cert_time_to_seconds(previous.getpeercert()["notAfter"])):
            self.assertIsNone(self.found(previous))
        self.tls.verify_mode = ssl.CERT_OPTIONAL
        self.assertIsNone(self.open())
        self.assertIsNone(self.found(previous))
        self.tls.verify_mode = ssl.CERT_REQUIRED
        self.tls.load_verify_locations(self.certs / "server.pem")
        self.assertIsNone(self.open())
        self.assertIsNone(self.found(previous))

    def test_cross_process_revoke_fences_and_still_old_hot_session_is_denied(self):
        pending = self.peers()[1]
        command = """import sys
from mobile_enrolled_phone_identity import EnrolledPhonePin, revoke_phone_certificate
pin = EnrolledPhonePin(*sys.argv[2:])
print("committed" if revoke_phone_certificate(directory=sys.argv[1], expected=pin, confirmed=True) else "not committed")
"""

        def revoke_child():
            cfg = (self.pin.deployment, self.pin.desktop, self.pin.workspace, self.pin.handset,
                   self.pin.origin, self.pin.client_sha256, self.pin.issuer_sha256)
            done = subprocess.run([sys.executable, "-BS", "-c", command, str(self.directory), *cfg],
                                  cwd=Path(phone.__file__).resolve().parent, check=True, timeout=6,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
            self.assertEqual(done.stderr, "")
            return done.stdout.strip()

        with self.verifier.admission(self.peers()[1]) as subject:
            self.assertIsNotNone(subject)
            self.assertEqual(revoke_child(), "not committed")
        self.assertEqual(revoke_child(), "committed")
        self.assertIsNone(self.found(pending, same=subject))
        self.assertIsNone(self.found(self.peers()[1]))
        self.assertIsNone(self.open())
        self.assertFalse(self.enroll())

    def test_storage_loss_or_recreated_epoch_does_not_revive_old_verifier(self):
        (db,) = self.directory.iterdir()
        db.rename(self.directory / "disconnected")
        self.assertIsNone(self.open())
        self.assertIsNone(self.found(self.peers()[1]))
        self.assertFalse(db.exists())
        self.assertTrue(self.enroll())  # Deliberate trusted reinitialization of test folder only.
        self.assertIsNone(self.found(self.peers()[1]))
        self.assertIsNotNone(self.found(self.peers()[1], verifier=self.open()))

    def test_failed_caller_does_not_rearm_connection_or_hold_registry_lock(self):
        tls = self.peers()[1]
        with self.assertRaisesRegex(ValueError, "fixture"):
            with self.verifier.admission(tls) as verified:
                self.assertIsNotNone(verified)
                raise ValueError("fixture")
        self.assertIsNone(self.found(tls))
        self.assertTrue(phone.revoke_phone_certificate(directory=self.directory, expected=self.pin,
                                                       confirmed=True))
