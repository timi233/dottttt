"""Synthetic NIC/listener/peer, real app TLS worker over a Unix socketpair.

Never binds a non-loopback address or changes a real interface. The exact
preflight and loaded TLS context use disposable, genuinely signed leaves.
PYTHONPATH=. python3 -B evidence/mobile/test_mobile_private_phone_network.py -v
"""
from contextlib import closing, contextmanager
from dataclasses import replace
from http.client import HTTPResponse
from ipaddress import IPv4Address, IPv4Interface
import json
import os
from pathlib import Path
import shutil
import socket
from socketserver import BaseServer
import ssl
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

from assistant_store import AssistantStore
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
import mobile_private_phone_network as private
from mobile_private_phone_preflight import PrivatePhonePreflightError, preflight_private_phone_transport
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, COOKIE_NAME
from server import Workbench
import test_mobile_private_phone_preflight as existing


ADDRESS = "192.168.24.6"
PORT = 8443
IFACE = "synthetic0"
CIDR = ADDRESS + "/24"
DNS = "agent.home.arpa"
APPROVED = ("192.168.24.10", 51234)
DENIED = {"status":"denied"}


class SyntheticAcceptor:
    """Does not create/lend an AF_INET socket. A pipe only wakes real selectors."""
    family = socket.AF_INET

    def __init__(self, *, lying_device=False, wrong_bound=None, refuse_pin=False):
        self.address = None
        self.device = b""
        self.lying_device = lying_device
        self.wrong_bound = wrong_bound
        self.refuse_pin = refuse_pin
        self.events = []
        self.r, self.w = os.pipe()
        self.closed = Event()

    def setsockopt(self, level, option, name):
        assert (level, option) == (socket.SOL_SOCKET, socket.SO_BINDTODEVICE)
        self.events.append(("pin", name))
        if self.refuse_pin:
            raise PermissionError("synthetic pin denied")
        self.device = name

    def getsockopt(self, level, option, size):
        assert (level, option, size) == (socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 16)
        return b"wrong0\0" if self.lying_device else self.device

    def bind(self, address):
        self.events.append(("bind", address))
        self.address = self.wrong_bound or address

    def listen(self, limit):
        self.events.append(("listen", limit))

    def getsockname(self):
        return self.address

    def fileno(self):
        return self.r

    def close(self):
        if not self.closed.is_set():
            self.events.append(("close",))
            os.close(self.r)
            os.close(self.w)
            self.closed.set()


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(socket, "SO_BINDTODEVICE")
                     and existing._OPENSSL, "synthetic Linux interface and TLS fixture")
class PrivatePhoneTransport(unittest.TestCase):
    openssl = classmethod(existing.PrivatePhoneTLSTests.openssl.__func__)
    make_ca = classmethod(existing.PrivatePhoneTLSTests.make_ca.__func__)
    make_leaf = classmethod(existing.PrivatePhoneTLSTests.make_leaf.__func__)

    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory(prefix="dot-private-phone-synthetic-cert-")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name).resolve()
        cls.ca = cls.make_ca("own")
        cls.leaf, cls.key = cls.make_leaf("valid", "DNS:" + DNS + ", IP:" + ADDRESS, 10)
        cls.new_leaf, cls.new_key = cls.make_leaf("other-exact", "DNS:" + DNS + ", IP:" + ADDRESS, 11)
        cls.wild_leaf, cls.wild_key = cls.make_leaf("no-exact-san", "DNS:*.home.arpa", 12)

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-private-phone-app-"))).resolve()
        self.db = directory / "assistant.sqlite"
        self.app = self.enterContext(closing(AssistantStore(self.db)))
        self.work = self.enterContext(closing(Workbench(self.db)))
        self.thread = self.app.new_thread("合成隔离接口的选定会话")["id"]
        self.inventory = (11, IPv4Interface(CIDR))
        self.config = private.PrivatePhoneNetwork(IFACE, CIDR, "192.168.24.0/27",
            f"https://{DNS}:{PORT}", self.ca, (DNS, (ADDRESS,)))
        self.client_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client_tls.load_verify_locations(cafile=self.ca)

    def open(self, **changes):
        return open_first_party_mobile_host(**(dict(enabled=True, assistant=self.app, workbench=self.work,
            thread_id=self.thread, local_model=LoopbackMobileTextProvider("never-invoked", 1, enabled=True),
            cert_file=self.leaf, key_file=self.key, private_network=self.config, confirm_private_network=True) | changes))

    def verify_inventory(self, name):
        self.assertEqual(name, IFACE)
        if self.inventory is None:
            raise PrivatePhonePreflightError("synthetic_link_lost")
        return self.inventory

    @contextmanager
    def synthetic_listener(self, **options):
        acceptor = SyntheticAcceptor(**options)

        def tcp_init(server, endpoint, handler, *, bind_and_activate=True):
            # If a default path tries to create an actual listener, fail the
            # test instead of accidentally binding the test-only IP.
            self.assertFalse(bind_and_activate)
            BaseServer.__init__(server, endpoint, handler)
            server.socket = acceptor

        try:
            with patch("mobile_private_phone_network._read_linux_interface", side_effect=self.verify_inventory), \
                 patch("mobile_first_party_host.TCPServer.__init__", new=tcp_init):
                yield acceptor
        finally:
            acceptor.close()

    def tls_request(self, host, peer=APPROVED, *, path="/mobile/pair/", method="GET",
                    client_name=DNS, authority=None, origin=None, data=None, plaintext=False):
        server_conn, client_conn = socket.socketpair()  # AF_UNIX, no LAN, no DNS.
        try:
            host._server.process_request(server_conn, peer)
            client_conn.settimeout(3)
            payload = b"" if data is None else json.dumps(data, separators=(",", ":")).encode()
            headers = {"Host": authority or host._server.endpoint.authority, "Connection":"close"}
            if origin is not None:
                headers["Origin"] = origin
            if data is not None:
                headers.update({"Content-Type":"application/json", "Content-Length":str(len(payload))})
            header = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
            request = (f"{method} {path} HTTP/1.1\r\n" + header + "\r\n").encode("ascii") + payload
            if plaintext:
                client_conn.sendall(request)
                try:
                    self.assertEqual(client_conn.recv(100), b"")
                except ConnectionResetError:
                    pass  # No plaintext HTTP response or redirect.
                return None
            with self.client_tls.wrap_socket(client_conn, server_hostname=client_name) as tls:
                tls.sendall(request)
                # Read exactly Content-Length, like a browser; TLS service
                # deliberately does not keep a request socket open for reuse.
                with closing(HTTPResponse(tls)) as response:
                    response.begin()
                    return response.status, dict(response.getheaders()), response.read()
        finally:
            client_conn.close()
            server_conn.close()

    def test_exact_tls_owner_pairing_peer_gates_and_no_redirects(self):
        with self.synthetic_listener() as acceptor, self.open() as host:
            self.assertEqual(acceptor.events[:3], [("pin", b"synthetic0\0"), ("bind", (ADDRESS, PORT)), ("listen", 8)])
            self.assertEqual(host.origin, f"https://{DNS}:{PORT}")
            self.assertEqual(self.tls_request(host)[0], 200)
            self.assertIsNone(self.tls_request(host, plaintext=True))
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.tls_request(host, client_name="different.home.arpa")
            with patch.object(host._server, "_worker", wraps=host._server._worker) as worker:
                for source in ("192.168.24.34", "192.168.24.0", "192.168.24.255", ADDRESS,
                               "192.168.25.10", "10.0.0.2", "127.0.0.1", "8.8.8.8", "::ffff:192.168.24.10"):
                    with self.subTest(source=source), self.assertRaises((OSError, ssl.SSLError)):
                        self.tls_request(host, (source, 51234))
                worker.assert_not_called()

            invite = host.pairing.new_invitation(confirmed=True)
            args = {"method":"POST", "path":CLAIM_ROUTE, "data":{"invite":invite.secret}}
            for wrong in ({"authority":f"{ADDRESS}:{PORT}", "origin":host.origin},
                          {"origin":f"https://{DNS}"}, {"authority":f"{DNS}:443", "origin":host.origin},
                          {"origin":"https://localhost"}, {"origin":None}):
                status, head, body = self.tls_request(host, **(args | wrong))
                self.assertEqual((status, json.loads(body)), (403, DENIED))
                self.assertNotIn("Location", head)
                self.assertNotIn("Set-Cookie", head)
            self.assertIsNone(host.pairing.snapshot().comparison)
            status, head, body = self.tls_request(host, **args, origin=host.origin)
            self.assertEqual(status, 200)
            self.assertNotIn("Location", head)
            claimed = json.loads(body)
            redeem = {"method":"POST", "path":REDEEM_ROUTE, "data":{"claim":claimed["claim"]}, "origin":host.origin}
            self.assertEqual(self.tls_request(host, **redeem)[0], 403)
            compare = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(compare, claimed["code"]))
            status, head, payload = self.tls_request(host, **redeem)
            self.assertEqual((status, json.loads(payload)), (200, {"state":"paired"}))
            self.assertIn(f"{COOKIE_NAME}=", head["Set-Cookie"])
            self.assertIn("Secure; HttpOnly; SameSite=Strict", head["Set-Cookie"])
            self.assertNotIn("Location", head)
        self.assertTrue(acceptor.closed.is_set())
        self.assertEqual(host.pairing.snapshot().phones, ())

    def test_interface_loss_rejects_and_revokes_even_without_new_traffic(self):
        with self.synthetic_listener() as acceptor, self.open() as host:
            invite = host.pairing.new_invitation(confirmed=True)
            code, _, raw = self.tls_request(host, method="POST", path=CLAIM_ROUTE,
                                            data={"invite":invite.secret}, origin=host.origin)
            self.assertEqual(code, 200)
            claim = json.loads(raw)
            self.assertTrue(host.pairing.approve(host.pairing.snapshot().comparison, claim["code"]))
            self.assertEqual(self.tls_request(host, method="POST", path=REDEEM_ROUTE,
                data={"claim":claim["claim"]}, origin=host.origin)[0], 200)
            device, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(device, confirmed=True))
            self.assertEqual(host.owner_controls.allow(device, self.thread, confirmed=True).state, "allowed")
            self.inventory = None  # Fake interface carrier/address lost; no new request.
            host._runner.join(timeout=2)
            self.assertFalse(host._runner.is_alive())
            self.assertFalse(host._ready.is_set())
            self.assertTrue(acceptor.closed.is_set())
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertIsNone(host.pairing.new_invitation(confirmed=True))
            self.assertFalse(host.allow_status_for_thread(device, confirmed=True))
            self.assertTrue(host.close())

    def test_private_binding_fail_closed_before_listen_and_does_not_take_other_socket(self):
        with patch("mobile_first_party_host._Server", side_effect=AssertionError("no socket startup")), \
             patch("mobile_private_phone_network._read_linux_interface", side_effect=self.verify_inventory):
            self.assertIsNone(self.open(enabled=False, private_network=object(), key_file=object()))
            for changes in ({"confirm_private_network":False}, {"confirm_private_network":1},
                            {"private_network":None}, {"private_network":object()},
                            {"private_network":replace(self.config, client_cidr="192.168.0.0/16")},
                            {"private_network":replace(self.config, client_cidr="192.168.25.0/27")},
                            {"private_network":replace(self.config, interface_name="synthetic0:alias")},
                            {"private_network":replace(self.config, interface_cidr=ADDRESS + "/25")},
                            {"private_network":replace(self.config, origin="https://8.8.8.8")},
                            {"private_network":replace(self.config, origin="https://0.0.0.0")},
                            {"private_network":replace(self.config, trusted_name_binding=None)},
                            {"cert_file":self.wild_leaf, "key_file":self.wild_key}):
                with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                    self.open(**changes)
            with patch("mobile_private_phone_network.sys.platform", "darwin"), self.assertRaisesRegex(
                    PrivatePhonePreflightError, "native_private_interface_binding_not_supported"):
                self.open()

        for failure, bind in (({"refuse_pin":True}, False), ({"lying_device":True}, False),
                              ({"wrong_bound":("192.168.24.7", PORT)}, True)):
            with self.synthetic_listener(**failure) as socket_stub:
                with self.assertRaises(ValueError):
                    self.open()
                self.assertTrue(socket_stub.closed.is_set())
                self.assertFalse(any(e[0] == "listen" for e in socket_stub.events))
                self.assertEqual(any(e[0] == "bind" for e in socket_stub.events), bind)

    def test_certificate_swap_after_verified_preflight_never_acquires_a_socket(self):
        cert = self.db.with_suffix(".pem")
        key = self.db.with_suffix(".key")
        shutil.copyfile(self.leaf, cert)
        shutil.copyfile(self.key, key)
        key.chmod(0o600)

        def substitute_after_preflight(**args):
            checked = preflight_private_phone_transport(**args)
            shutil.copyfile(self.new_leaf, cert)
            shutil.copyfile(self.new_key, key)
            return checked

        with patch("mobile_first_party_host._Server", side_effect=AssertionError("no acquired socket")), \
             patch("mobile_private_phone_network._read_linux_interface", side_effect=self.verify_inventory), \
             patch("mobile_private_phone_network.preflight_private_phone_transport", side_effect=substitute_after_preflight):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "private_tls_leaf_changed_after_preflight"):
                self.open(cert_file=cert, key_file=key)

    def test_native_inventory_parses_linux_struct_and_rejects_alias_mask_or_down(self):
        probe = MagicMock()
        returned_flags = private._IFF_UP | private._IFF_RUNNING
        returned_mask = "255.255.255.0"

        def ioctl(_fd, op, template):
            self.assertEqual(template[:16].split(b"\0", 1)[0], IFACE.encode())
            result = bytearray(40)
            if op == private._SIOCGIFFLAGS:
                struct.pack_into("=H", result, 16, returned_flags)
            else:
                struct.pack_into("=H", result, 16, socket.AF_INET)
                result[20:24] = IPv4Address(ADDRESS if op == private._SIOCGIFADDR else returned_mask).packed
            return bytes(result)

        with patch("mobile_private_phone_network.socket.socket", return_value=probe), \
             patch("mobile_private_phone_network.socket.if_nametoindex", return_value=11), \
             patch("fcntl.ioctl", side_effect=ioctl):
            self.assertEqual(private._read_linux_interface(IFACE), (11, IPv4Interface(CIDR)))
            returned_mask = "255.255.0.255"
            with self.assertRaisesRegex(PrivatePhonePreflightError, "invalid_netmask"):
                private._read_linux_interface(IFACE)
            returned_flags = private._IFF_UP | private._IFF_LOOPBACK
            with self.assertRaisesRegex(PrivatePhonePreflightError, "not_up"):
                private._read_linux_interface(IFACE)


if __name__ == "__main__":
    unittest.main()
