"""Actual synthetic native client TLS; never actual phone trust or route proof."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import socket
import ssl
from threading import Thread
import unittest
from unittest.mock import patch

from mobile_enrolled_phone_peer import EnrolledDesktopPeerPin, prepare_enrolled_desktop_peer
import test_mobile_enrolled_phone_loopback as fixture


@unittest.skipIf(getattr(fixture.FixedEnrolledSite,"__unittest_skip__",False),"native Linux TLS fixture")
class NativePeer(unittest.TestCase):
    setUpClass = classmethod(fixture.FixedEnrolledSite.setUpClass.__func__)
    setUp,digest,server,approve = (fixture.FixedEnrolledSite.setUp,fixture.FixedEnrolledSite.digest,
                                fixture.FixedEnrolledSite.server,fixture.FixedEnrolledSite.approve)

    def client(self):
        c=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        c.minimum_version=ssl.TLSVersion.TLSv1_3
        c.hostname_checks_common_name=False
        c.load_verify_locations(self.assets/"server.pem")
        c.load_cert_chain(self.assets/"desktop.pem",self.assets/"desktop.key",password=b"")
        return c

    def expected(self, **updates):
        return replace(EnrolledDesktopPeerPin(self.pin,"127.0.0.1","127.0.0.1",
            (self.host,("127.0.0.1",)),self.digest("primary"),self.digest("server")),**updates)

    def prepare(self,c,expected=None, **updates):
        return prepare_enrolled_desktop_peer(**(dict(enabled=True,confirmed=True,
            client_tls=c,expected=expected or self.expected(),loopback_rehearsal=True)|updates))

    def observe(self,c,checker,*,server=None,host=None,mutate=None,expected=True):
        # The test-only pre-existing literal loopback socket and real TLS
        # contexts are the same ones used by the enrolled server fixtures.
        listener=self.listener
        listener.settimeout(4)
        ready=[]
        server=server or self.phone_tls
        def accept():
            with closing(listener.accept()[0]) as stream:
                stream.settimeout(3)
                try:
                    with server.wrap_socket(stream,server_side=True) as peer:
                        ready.append(sha256(peer.getpeercert(binary_form=True)).hexdigest() == self.pin.client_sha256)
                except ssl.SSLError:
                    ready.append(False)
        worker=Thread(target=accept,daemon=True);worker.start()
        try:
            with closing(socket.socket(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP)) as raw:
                raw.settimeout(3);raw.connect(("127.0.0.1", self.port))
                with c.wrap_socket(raw,server_hostname=host or self.host) as peer:
                    if mutate: mutate(peer)
                    evidence=checker.verify(peer)
                    if expected:
                        self.assertIsNotNone(evidence)
                    else:
                        self.assertIsNone(evidence)
                    return evidence
        finally:
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(ready,[True])

    def test_default_inert_then_real_tls_observation_is_only_loopback(self):
        with patch("mobile_enrolled_phone_peer._strict_client_root",side_effect=AssertionError("disabled touched trust")):
            self.assertIsNone(prepare_enrolled_desktop_peer())
            self.assertIsNone(prepare_enrolled_desktop_peer(enabled=True))
        c=self.client()
        with patch("socket.socket",side_effect=AssertionError("preflight created a socket")), patch(
                "socket.getaddrinfo",side_effect=AssertionError("preflight resolved DNS")):
            peer=self.prepare(c)
        self.assertIsNotNone(peer)
        evidence=self.observe(c,peer)
        self.assertEqual(evidence.route,"loopback_rehearsal")
        self.assertEqual(evidence.observed_tls_version,"TLSv1.3")
        self.assertFalse(evidence.physical_phone_tls_trust_verified)
        self.assertFalse(evidence.physical_phone_route_verified)
        self.assertFalse(evidence.browser_origin_verified)

    def test_private_configuration_never_promoted_from_loopback_handshake(self):
        c=self.client()
        real_private=self.expected(server_ipv4="192.168.72.1",phone_ipv4="192.168.72.2",
                     trusted_name_binding=(self.host,("192.168.72.1",)))
        proof=self.prepare(c,real_private,loopback_rehearsal=False)
        self.assertIsNotNone(proof,"private config is a proposal, not a connection observation")
        self.observe(c,proof,expected=False)
        self.assertIsNone(self.prepare(c,real_private))  # no private route in rehearsal mode
        self.assertIsNone(self.prepare(c,self.expected(),loopback_rehearsal=False))
        for bad in (replace(real_private,server_ipv4="0.0.0.0"),
                    replace(real_private,phone_ipv4="8.8.8.8"),
                    replace(real_private,phone_ipv4=real_private.server_ipv4),
                    replace(real_private,trusted_name_binding=(self.host,("192.168.72.1","192.168.72.2"))),
                    replace(real_private,trusted_name_binding=(self.host,("192.168.72.3",)))):
            self.assertIsNone(self.prepare(c,bad,loopback_rehearsal=False))

    def test_chain_and_exact_pin_are_independent(self):
        c=self.client()
        fake_leaf="1"*64
        proof=self.prepare(c,self.expected(server_leaf_sha256=fake_leaf))
        self.assertIsNotNone(proof)
        self.observe(c,proof,expected=False)
        self.assertIsNone(self.prepare(c,self.expected(server_issuer_sha256="2"*64)))
        alias="other.test.invalid"
        mismatched=self.expected(enrollment=replace(self.pin,origin=f"https://{alias}:{self.port}"),
                                 trusted_name_binding=(alias,("127.0.0.1",)))
        checked=self.prepare(c,mismatched)
        self.assertIsNotNone(checked)
        self.observe(c,checked,expected=False)
        other=self.client();other.load_verify_locations(self.assets/"desk-root.pem")
        self.assertIsNone(self.prepare(other),"no additional ambient trust roots")
        weak=self.client();weak.hostname_checks_common_name=True
        self.assertIsNone(self.prepare(weak))
        weak=self.client();weak.check_hostname=False
        self.assertIsNone(self.prepare(weak))
        weak=self.client();weak.minimum_version=ssl.TLSVersion.TLSv1_2
        self.assertIsNone(self.prepare(weak))
        weak=self.client();weak.check_hostname=False;weak.verify_mode=ssl.CERT_NONE
        self.assertIsNone(self.prepare(weak))

    def test_wildcard_trusted_chain_and_matching_pin_still_lacks_exact_DNS_SAN(self):
        # The ordinary verified TLS client accepts *.test.invalid for this
        # DNS name; the independently pinned leaf still has no exact SAN.
        c=self.client();host="phone.test.invalid"
        new_pin=replace(self.pin,origin=f"https://{host}:{self.port}")
        expected=self.expected(enrollment=new_pin,trusted_name_binding=(host,("127.0.0.1",)),
                               server_leaf_sha256=self.digest("wildcard"))
        proof=self.prepare(c,expected)
        self.assertIsNotNone(proof)
        self.observe(c,proof,server=self.server("wildcard","client"),host=host,expected=False)

    def test_changed_context_and_wrong_context_identity_are_refused(self):
        c=self.client();peer=self.prepare(c)
        other=self.client();different=self.prepare(other)
        self.observe(c,different,expected=False)
        self.observe(c,peer,mutate=lambda _:setattr(c,"check_hostname",False),expected=False)
        self.assertIsNone(self.prepare(c))
