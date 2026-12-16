"""Offline coordinator checks. All certificates are disposable test fixtures."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import mobile_coordinator_device_proof as proof


_SCOPE = dict(deployment="test", desktop="desktop-1", workspace="workspace-1")
_PIN = proof.DesktopCertificatePin(**_SCOPE, client_sha256="ab" * 32)


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cfg = dict(directory=self.directory, expected=_PIN)

    def test_disabled_malformed_unconfirmed_or_non_posix_does_no_io(self):
        opts = dict(enabled=True, confirmed=True, **self.cfg)
        with patch.object(proof, "_connect", side_effect=AssertionError("touched storage")):
            for change in [dict(enabled=1), dict(confirmed=1), dict(expected={}),
                           dict(expected=replace(_PIN, desktop=" ")),
                           dict(expected=replace(_PIN, deployment="x" * 81)),
                           dict(expected=replace(_PIN, workspace="test/../other")),
                           dict(expected=replace(_PIN, client_sha256="AB" * 32))]:
                self.assertFalse(proof.enroll_desktop_certificate(**dict(opts, **change)))
            self.assertIsNone(proof.open_desktop_verifier(**self.cfg))
            self.assertFalse(proof.revoke_desktop_certificate(**self.cfg))
        with patch.object(os, "name", "nt"):
            self.assertFalse(proof.enroll_desktop_certificate(**opts))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_ambient_ca_never_substitutes_for_an_enrolled_ca(self):
        with patch.object(ssl.SSLContext, "cert_store_stats", return_value={"x509": 1}), \
             patch.object(proof, "_issuer", side_effect=AssertionError("ambient CA accepted")):
            self.assertIsNone(proof.open_desktop_verifier(enabled=True, **self.cfg))

    @unittest.skipUnless(os.name == "posix", "private POSIX coordinator")
    def test_no_missing_file_recovery_or_silent_rebinding(self):
        enroll = dict(enabled=True, confirmed=True, **self.cfg)
        self.assertFalse(proof.revoke_desktop_certificate(confirmed=True, **self.cfg))
        self.assertEqual(list(self.directory.iterdir()), [])
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(lambda _: proof.enroll_desktop_certificate(**enroll), range(4))), 1)
        db, = self.directory.iterdir()
        self.assertEqual(db.stat().st_mode & 0o077, 0)
        self.assertFalse(proof.revoke_desktop_certificate(
            confirmed=True, directory=self.directory, expected=replace(_PIN, client_sha256="00" * 32)))
        self.assertTrue(proof.revoke_desktop_certificate(confirmed=True, **self.cfg))
        self.assertFalse(proof.enroll_desktop_certificate(**enroll))
        self.assertFalse(proof.revoke_desktop_certificate(confirmed=True, **self.cfg))
        db.write_bytes(b"not a registry")
        self.assertFalse(proof.enroll_desktop_certificate(**enroll))
        self.assertFalse(proof.revoke_desktop_certificate(confirmed=True, **self.cfg))
        self.assertEqual(db.read_bytes(), b"not a registry")

    @unittest.skipUnless(os.name == "posix", "private POSIX coordinator")
    def test_shared_path_link_alias_and_stray_sidecar_refused(self):
        def enroll(folder):
            return proof.enroll_desktop_certificate(directory=folder, expected=_PIN, enabled=True, confirmed=True)
        folder = self.directory / "private"
        folder.mkdir(mode=0o700)
        alias = self.directory / "alias"
        alias.symlink_to(folder, target_is_directory=True)
        self.assertFalse(enroll(alias))
        folder.chmod(0o755)
        self.assertFalse(enroll(folder))
        folder.chmod(0o700)
        sidecar = folder / (proof._REGISTRY + "-journal")
        sidecar.touch(mode=0o600)
        self.assertFalse(enroll(folder))
        sidecar.unlink()
        self.assertTrue(enroll(folder))
        db, = folder.iterdir()
        os.link(db, self.directory / "linked")
        self.assertFalse(proof.revoke_desktop_certificate(directory=folder, expected=_PIN, confirmed=True))


@unittest.skipUnless(os.name == "posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "TLS 1.3, OpenSSL CLI and private POSIX coordinator required")
class DeviceProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("ambient runtime roots; use an isolated TLS runtime")
        if not subprocess.check_output(["openssl", "version"], timeout=5).startswith(b"OpenSSL "):
            raise unittest.SkipTest("fixture generation requires OpenSSL")
        from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory()))
        _certificates(cls.assets)
        cls.pin = replace(_PIN, client_sha256=sha256(_der(cls.assets / "desktop.pem")).hexdigest())
        # Same issuer, subject and key, but a different valid leaf.
        (cls.assets / "other.ext").write_text(
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=clientAuth\n", encoding="ascii")
        for args in (("req", "-new", "-key", "desktop.key", "-subj", "/CN=desktop", "-out", "other.csr"),
                     ("x509", "-req", "-in", "other.csr", "-CA", "client.pem", "-CAkey", "client.key",
                      "-set_serial", "303", "-days", "1", "-extfile", "other.ext", "-out", "other.pem")):
            subprocess.run(["openssl", *args], cwd=cls.assets, check=True, timeout=10,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def setUp(self):
        for item in ("socket.socket", "socket.getaddrinfo", "ssl.SSLContext.load_default_certs"):
            self.enterContext(patch(item, side_effect=AssertionError("network or ambient trust")))
        self.directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cfg = dict(directory=self.directory, expected=self.pin)
        self.server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server.load_cert_chain(self.assets / "primary.pem", self.assets / "primary.key")
        self.server.load_verify_locations(self.assets / "client.pem")
        self.server.verify_mode = ssl.CERT_REQUIRED
        self.assertIsNone(self.open())
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(proof.enroll_desktop_certificate(enabled=True, confirmed=True, **self.cfg))
        self.verifier = self.open()
        self.assertIsNotNone(self.verifier)

    def open(self, **changes):
        options = dict(enabled=True, tls_context=self.server, **self.cfg)
        return proof.open_desktop_verifier(**{**options, **changes})

    def peers(self, leaf="desktop"):
        from evidence.mobile.test_outbound_transport_acceptance import _HOST
        from evidence.mobile.outbound_tls_preflight import _negotiate
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(self.assets / "server.pem")
        if leaf:
            client.load_cert_chain(self.assets / (leaf + ".pem"), self.assets / "desktop.key")
        return _negotiate(client, self.server, _HOST)

    def check(self, peer, *, allowed=False, verifier=None, **changes):
        v = verifier or self.verifier
        with v.admission(peer, **dict(_SCOPE, **changes)) as granted:
            self.assertIs(granted, v.handle if allowed else None)

    def test_exact_peer_one_take_even_across_multiple_verifiers(self):
        client, server = self.peers()
        self.check(client)
        self.check(server, allowed=True)
        self.check(server)
        reopened = self.open()
        self.assertIsNot(reopened.handle, self.verifier.handle)
        self.check(server, verifier=reopened)
        self.check(self.peers()[1], allowed=True, verifier=reopened)

    def test_no_client_certificate_or_reissued_leaf(self):
        with self.assertRaises(ssl.SSLError):
            self.peers(leaf=None)
        self.check(self.peers(leaf="other")[1])
        self.check(self.peers()[1].getpeercert(binary_form=True))
        self.check(self.server.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_side=True))

    def test_binding_mismatch_fails_both_open_and_admission(self):
        for field in _SCOPE:
            change = {field: "other"}
            self.assertIsNone(self.open(expected=replace(self.pin, **change)))
            self.check(self.peers()[1], **change)
        self.assertIsNone(self.open(expected=_PIN))
        self.check(self.peers()[1], workspace=None)

    def test_invalid_context_protocol_trust_drift_or_expired_peer(self):
        self.server.maximum_version = ssl.TLSVersion.TLSv1_2
        self.check(self.peers()[1])
        self.server.maximum_version = ssl.TLSVersion.MAXIMUM_SUPPORTED
        peer = self.peers()[1]
        with patch.object(proof, "time", return_value=ssl.cert_time_to_seconds(peer.getpeercert()["notAfter"])):
            self.check(peer)
        self.server.verify_mode = ssl.CERT_OPTIONAL
        self.assertIsNone(self.open())
        self.check(peer)
        self.server.verify_mode = ssl.CERT_REQUIRED
        self.server.load_verify_locations(self.assets / "server.pem")
        self.assertIsNone(self.open())
        self.check(peer)

    def test_revocation_waits_for_synchronous_take_then_fences_existing_and_future_verifiers(self):
        started = Event()

        def revoke():
            started.set()
            return proof.revoke_desktop_certificate(confirmed=True, **self.cfg)

        other = self.open()
        pending = self.peers()[1]
        with ThreadPoolExecutor(1) as pool:
            with self.verifier.admission(self.peers()[1], **_SCOPE) as handle:
                self.assertIs(handle, self.verifier.handle)
                revoked = pool.submit(revoke)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    revoked.result(.05)
            self.assertTrue(revoked.result(2))
        self.check(pending, verifier=other)
        self.check(self.peers()[1])
        self.assertIsNone(self.open())
        self.assertFalse(proof.enroll_desktop_certificate(enabled=True, confirmed=True, **self.cfg))

    def test_caller_failure_releases_lock_unmodified_and_does_not_rearm_tls(self):
        peer = self.peers()[1]
        with self.assertRaisesRegex(ValueError, "^caller$"):
            with self.verifier.admission(peer, **_SCOPE) as handle:
                self.assertIs(handle, self.verifier.handle)
                raise ValueError("caller")
        self.check(peer)
        self.assertTrue(proof.revoke_desktop_certificate(confirmed=True, **self.cfg))

    def test_activity_is_only_registry_state_and_refuses_trust_changes(self):
        with self.assertRaisesRegex(ValueError, "^caller$"):
            with self.verifier.activity() as active:
                self.assertIs(active, True)
                raise ValueError("caller")
        # A live registry alone never authenticates desktop traffic.
        self.check(None)
        with self.verifier.activity() as active:
            self.assertIs(active, True)
        self.server.verify_mode = ssl.CERT_OPTIONAL
        with self.verifier.activity() as active:
            self.assertIs(active, False)

    def test_activity_fences_local_release_and_cross_process_revoke(self):
        revoke = '''import sys
from mobile_coordinator_device_proof import DesktopCertificatePin, revoke_desktop_certificate
pin = DesktopCertificatePin(*sys.argv[2:])
done = revoke_desktop_certificate(directory=sys.argv[1], expected=pin, confirmed=True)
print("committed" if done else "not committed")
'''

        def revoke_in_another_process():
            child = subprocess.run(
                [sys.executable, "-BS", "-c", revoke, str(self.directory), self.pin.deployment,
                 self.pin.desktop, self.pin.workspace, self.pin.client_sha256],
                cwd=Path(proof.__file__).resolve().parent, check=True, timeout=5,
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
            )
            return child.stdout.strip()

        before_revoke = self.peers()[1]
        reopened = self.open()
        with self.verifier.activity() as active:
            self.assertIs(active, True)
            # Failed revocation must never be reported as committed; holds an
            # actual SQLite write lock in another interpreter, not a mock.
            self.assertEqual(revoke_in_another_process(), "not committed")
        with reopened.activity() as active:
            self.assertIs(active, True)
        self.assertEqual(revoke_in_another_process(), "committed")
        for prior_verifier in (self.verifier, reopened):
            with prior_verifier.activity() as active:
                self.assertIs(active, False)
            self.check(before_revoke, verifier=prior_verifier)
        self.assertIsNone(self.open())

    def test_damaged_or_replaced_registry_does_not_revive_old_verifier(self):
        db, = self.directory.iterdir()
        db.write_bytes(b"malformed")
        self.assertIsNone(self.open())
        self.check(self.peers()[1])
        db.rename(self.directory / "damaged")
        self.check(self.peers()[1])
        self.assertFalse(db.exists())
        self.assertTrue(proof.enroll_desktop_certificate(enabled=True, confirmed=True, **self.cfg))
        self.check(self.peers()[1])
        with self.verifier.activity() as active:
            self.assertIs(active, False)
        replacement = self.open()
        with replacement.activity() as active:
            self.assertIs(active, True)
        self.check(self.peers()[1], allowed=True, verifier=replacement)
