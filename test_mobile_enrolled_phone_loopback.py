"""Private synthetic TLS and kernel loopback testing of enrolled endpoint preflight.

Run in a sealed network namespace via the existing loopback-only test
preparation. No installed listeners, real handset keys, DNS or system trust.
"""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import socket
import ssl
from subprocess import DEVNULL, run
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from mobile_enrolled_phone_identity import (
    EnrolledPhonePin, PhoneListenerTrustProfile, approve_enrolled_phone_listener,
)
import mobile_enrolled_phone_loopback as site
from mobile_readonly_protocol import TrustedMobileEndpoint


class InertEndpoint(unittest.TestCase):
    def test_disabled_or_unconfirmed_does_not_touch_a_socket_or_tls(self):
        with patch.object(site, "_socket_snapshot", side_effect=AssertionError("touched socket")), patch.object(
                site, "_verified_handshake", side_effect=AssertionError("touched TLS")):
            self.assertFalse(site.verify_enrolled_loopback_endpoint())
            self.assertFalse(site.verify_enrolled_loopback_endpoint(enabled=True))
            self.assertFalse(site.verify_enrolled_loopback_endpoint(enabled=1, confirmed=True))

    def test_non_linux_preflight_is_inert_before_endpoint_socket_or_tls(self):
        # Exact public argument types despite no actual socket, cert, or context.
        endpoint = TrustedMobileEndpoint("https://phone.test.invalid:9443")
        phone = object.__new__(PhoneListenerTrustProfile)
        for platform in ("darwin", "freebsd14", "win32"):
            with self.subTest(platform=platform), patch.object(site.sys, "platform", platform), patch.object(
                    site, "_check_origin", side_effect=AssertionError("touched endpoint")), patch.object(
                    site, "_socket_snapshot", side_effect=AssertionError("touched socket")), patch.object(
                    site, "_verified_handshake", side_effect=AssertionError("touched TLS")), patch(
                    "socket.socket", side_effect=AssertionError("created socket")):
                self.assertIs(site.verify_enrolled_loopback_endpoint(
                    enabled=True, confirmed=True, endpoint=endpoint, phone=phone, fixed_port=9443,
                    expected_server_leaf_sha256="a" * 64, expected_server_issuer_sha256="b" * 64,
                ), False)


@unittest.skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
                     "dedicated private Linux TLS fixture required")
class FixedEnrolledSite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from evidence.mobile.outbound_tls_roundtrip_fixture import require_isolation
        from evidence.mobile.test_outbound_transport_acceptance import _certificates

        try:
            require_isolation()
        except RuntimeError:
            raise unittest.SkipTest("sealed loopback-only namespace required") from None
        if not all(hasattr(socket, option) for option in ("SO_ACCEPTCONN", "SO_PROTOCOL", "SO_REUSEPORT")):
            raise unittest.SkipTest("Linux native listener readback required")
        if ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"]:
            raise unittest.SkipTest("no ambient trust permitted")
        cls.assets = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        _certificates(cls.assets)  # server root, handset root and bounded synthetic leaf pairs

        def openssl(*args):
            run(["openssl", *args], cwd=cls.assets, check=True, timeout=10,
                stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)

        new = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes")
        openssl("req", "-x509", *new, "-days", "1", "-subj", "/CN=Fixture desktop issuer",
                "-keyout", "desk-root.key", "-out", "desk-root.pem",
                "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")
        for serial, (name, subject, extra, issuer) in enumerate((
                ("wildcard", "Wildcard fixture", "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:*.test.invalid\n",
                 "server"),
                ("cn-only", "phone.test.invalid", "extendedKeyUsage=serverAuth\n", "server"),
                ("probe", "Offline verification probe", "extendedKeyUsage=clientAuth\n", "client")), 201):
            (cls.assets / "proof.ext").write_text(
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n" + extra, encoding="ascii")
            openssl("req", "-new", *new, "-subj", "/CN=" + subject, "-keyout", name + ".key", "-out", name + ".csr")
            openssl("x509", "-req", "-in", name + ".csr", "-CA", issuer + ".pem", "-CAkey", issuer + ".key",
                    "-set_serial", str(serial), "-days", "1", "-extfile", "proof.ext", "-out", name + ".pem")
        for key in cls.assets.glob("*.key"):
            key.chmod(0o600)

    def setUp(self):
        from evidence.mobile.test_outbound_transport_acceptance import _HOST

        self.host = _HOST
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)) as choose:
            choose.bind(("127.0.0.1", 0))
            self.port = choose.getsockname()[1]
        # No implicit port selection by a production helper or by request data.
        self.listener = self.enterContext(closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)))
        self.listener.bind(("127.0.0.1", self.port))
        self.listener.listen(1)
        self.endpoint = TrustedMobileEndpoint(f"https://{self.host}:{self.port}")
        self.pin = EnrolledPhonePin("test", "desk", "workspace", "phone", self.endpoint.origin,
                                   self.digest("desktop"), self.digest("client"))
        self.phone_tls = self.server("primary", "client")
        self.desk_tls = self.server("primary", "desk-root")
        self.probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.probe.minimum_version = ssl.TLSVersion.TLSv1_3
        self.probe.hostname_checks_common_name = False
        self.probe.load_verify_locations(self.assets / "server.pem")
        self.probe.load_cert_chain(self.assets / "probe.pem", self.assets / "probe.key", password=b"")
        self.phone = self.approve()
        self.assertIsNotNone(self.phone)

    def digest(self, stem):
        from evidence.mobile.test_outbound_transport_acceptance import _der
        return sha256(_der(self.assets / (stem + ".pem"))).hexdigest()

    def server(self, leaf, issuer):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.num_tickets = 0
        ctx.load_cert_chain(self.assets / (leaf + ".pem"), self.assets / (leaf + ".key"), password=b"")
        ctx.load_verify_locations(self.assets / (issuer + ".pem"))
        return ctx

    def approve(self, **changes):
        return approve_enrolled_phone_listener(**(dict(
            enabled=True, confirmed=True, expected=self.pin, tls_context=self.phone_tls,
            desktop_issuer_sha256=self.digest("desk-root")) | changes))

    def verify(self, **changes):
        return site.verify_enrolled_loopback_endpoint(**(dict(
            enabled=True, confirmed=True, listener=self.listener, endpoint=self.endpoint,
            phone=self.phone, fixed_port=self.port, trusted_name_binding=(self.host, ("127.0.0.1",)),
            desktop_tls=self.desk_tls, probe_tls=self.probe, expected_server_leaf_sha256=self.digest("primary"),
            expected_server_issuer_sha256=self.digest("server")) | changes))

    def test_exact_preselected_name_port_and_loaded_leaf_on_a_live_ipv4_listener(self):
        with patch("socket.socket", side_effect=AssertionError("new socket")), patch(
                "socket.getaddrinfo", side_effect=AssertionError("DNS lookup")):
            self.assertTrue(self.verify())
        outcomes = []

        def accept():
            self.listener.settimeout(3)
            raw, peer = self.listener.accept()
            with raw:
                raw.settimeout(3)
                with self.phone_tls.wrap_socket(raw, server_side=True) as tls:
                    outcomes.append((peer[0], tls.getsockname(), tls.version(), tls.session_reused))
                    tls.sendall(b"p")  # one fixture byte, no HTTP, authorization or state

        worker = Thread(target=accept, daemon=True)
        worker.start()
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)) as raw:
            raw.settimeout(3)
            raw.connect(("127.0.0.1", self.port))
            with self.probe.wrap_socket(raw, server_hostname=self.host) as tls:
                self.assertEqual(tls.server_hostname, self.host)
                self.assertEqual(sha256(tls.getpeercert(binary_form=True)).hexdigest(), self.digest("primary"))
                self.assertEqual(tls.recv(1), b"p")
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(outcomes, [("127.0.0.1", ("127.0.0.1", self.port), "TLSv1.3", False)])

    def test_linux_kernel_listen_flag_nonzero_instead_of_literal_one(self):
        real = site._Socket.getsockopt

        def native_flag(sock, level, option, *args):
            value = real(sock, level, option, *args)
            return 2 if level == socket.SOL_SOCKET and option == socket.SO_ACCEPTCONN and value else value

        with patch.object(site._Socket, "getsockopt", native_flag):
            self.assertTrue(self.verify())
            self.listener.close()
            with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)) as idle:
                idle.bind(("127.0.0.1", self.port))
                self.assertFalse(self.verify(listener=idle))

    def test_exact_site_and_explicit_address_do_not_follow_http_or_dns(self):
        wrong_name = "other.invalid"
        for field, value in (
                ("endpoint", {"Host": self.endpoint.authority}), ("endpoint", TrustedMobileEndpoint(
                    f"https://{wrong_name}:{self.port}")),
                ("endpoint", TrustedMobileEndpoint(f"https://127.0.0.1:{self.port}")),
                ("endpoint", TrustedMobileEndpoint(f"https://{self.host}")), ("fixed_port", True),
                ("fixed_port", 0), ("fixed_port", 443), ("fixed_port", self.port - 1),
                ("trusted_name_binding", None), ("trusted_name_binding", (wrong_name, ("127.0.0.1",))),
                ("trusted_name_binding", (self.host, ("127.0.0.1", "127.0.0.2"))),
                ("trusted_name_binding", (self.host, ("127.0.0.2",)))):
            with self.subTest(field=field, value=value), patch.object(
                    site, "_verified_handshake", side_effect=AssertionError("invalid authority reached TLS")):
                self.assertFalse(self.verify(**{field: value}))

    def test_reject_wildcard_unlistening_other_loopback_udp_and_closed_socket(self):
        for bind, sock_type, proto, listen in (
                (("0.0.0.0", 0), socket.SOCK_STREAM, socket.IPPROTO_TCP, False),
                (("127.0.0.2", self.port), socket.SOCK_STREAM, socket.IPPROTO_TCP, True),
                (("127.0.0.1", self.port), socket.SOCK_DGRAM, socket.IPPROTO_UDP, False),
                (("127.0.0.1", 0), socket.SOCK_STREAM, socket.IPPROTO_TCP, False)):
            with self.subTest(bind=bind, type=sock_type), closing(socket.socket(socket.AF_INET, sock_type, proto)) as wrong:
                wrong.bind(bind)
                if listen:
                    wrong.listen(1)
                self.assertFalse(self.verify(listener=wrong))
        self.listener.close()
        self.assertFalse(self.verify())

    def test_other_valid_leaf_same_name_and_chain_is_not_current_identity(self):
        self.assertTrue(self.verify())
        self.phone_tls.load_cert_chain(
            self.assets / "rotated.pem", self.assets / "rotated.key", password=b"")
        self.assertFalse(self.verify())
        self.assertFalse(self.verify(expected_server_leaf_sha256="a" * 64))

    def test_cn_and_matching_wildcard_are_not_an_exact_dns_san(self):
        name = "phone.test.invalid"
        endpoint = TrustedMobileEndpoint(f"https://{name}:{self.port}")
        for leaf in ("wildcard", "cn-only"):
            server = self.server(leaf, "client")
            pinned = self.approve(expected=replace(self.pin, origin=endpoint.origin), tls_context=server)
            self.assertIsNotNone(pinned)
            self.assertFalse(self.verify(phone=pinned, endpoint=endpoint, expected_server_leaf_sha256=self.digest(leaf),
                                         trusted_name_binding=(name, ("127.0.0.1",))))

    def test_desktop_and_probe_trust_are_exact_independent_roles(self):
        fabricated = self.approve(desktop_issuer_sha256="1"*64)
        self.assertIsNotNone(fabricated)  # Old trust profile alone did not prove the actual desktop root.
        self.assertFalse(self.verify(phone=fabricated))
        self.assertFalse(self.verify(desktop_tls=self.phone_tls))
        self.assertFalse(self.verify(phone=replace(self.phone, _issuer=b"forged")))
        self.assertFalse(self.verify(expected_server_issuer_sha256="a"*64))
        self.probe.hostname_checks_common_name = True
        self.assertFalse(self.verify())
        self.probe.hostname_checks_common_name = False
        self.probe.load_verify_locations(self.assets / "desk-root.pem")
        self.assertFalse(self.verify())

    def test_scope_or_socket_drift_after_tls_proof_is_denied(self):
        real = site._verified_handshake

        def stale_binding(*args):
            proof = real(*args)
            self.listener.close()
            return proof

        with patch.object(site, "_verified_handshake", side_effect=stale_binding):
            self.assertFalse(self.verify())


    @unittest.skipUnless(hasattr(socket, "SO_REUSEPORT"), "explicit shared port socket option unavailable")
    def test_shared_port_and_optional_native_callback_stay_inert(self):
        self.phone_tls.sni_callback = lambda *_: None
        self.assertFalse(self.verify())
        self.phone_tls.sni_callback = None
        self.assertTrue(self.verify())
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self.assertFalse(self.verify())
