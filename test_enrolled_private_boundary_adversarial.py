"""Refusal proof for explicitly opted-in Linux private enrolled interfaces.

Only disposable TLS identities and sealed loopback-only namespaces are used.
No positive network claim: the synthetic inventory cases must still fail on
actual kernel socket state; IP_FREEBIND supplies an unassigned, unreachable
test address, not a real private peer or a live interface.
"""
from contextlib import closing
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Interface
from shutil import which
import os
import socket
from subprocess import run
import ssl
import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch

import mobile_enrolled_phone_loopback as network
import test_mobile_enrolled_pairing_listener as fixture
from evidence.mobile.test_outbound_owner_process_ipc import _isolated

ADDRESS = "192.168.240.1"
CIDR = ADDRESS + "/30"
PEER = "192.168.240.2"
TOO_LONG = "dot-no-interface"
DEVICE = "dot-no-peer0"


class PrivateEnrolledConfigAdversarial(TestCase):
    def test_only_one_canonical_usable_rfc1918_interface_and_exact_peer(self):
        exact = network.EnrolledPrivateEndpoint(DEVICE, 17, CIDR, PEER)
        self.assertEqual(network._private_config(exact), (IPv4Interface(CIDR), IPv4Address(PEER)))
        for invalid in (
            {"interface_index":True},
            {"interface_index":0},
            {"interface_index":-1},
            {"interface_name":""},
            {"interface_name":TOO_LONG},
            {"interface_name":"bad/name"},
            {"interface_name":" x"},
            {"interface_name":"任何"},
            {"interface_cidr":ADDRESS+"/31"},
            {"interface_cidr":ADDRESS+"/32"},
            {"interface_cidr":ADDRESS+"/23"},
            {"interface_cidr":"192.168.240.0/30"},
            {"interface_cidr":"192.168.240.3/30"},
            {"interface_cidr":"192.168.240.01/30"},
            {"interface_cidr":"8.8.8.1/30","peer_ipv4":"8.8.8.2"},
            {"interface_cidr":"100.64.0.1/30","peer_ipv4":"100.64.0.2"},
            {"interface_cidr":"169.254.3.1/30","peer_ipv4":"169.254.3.2"},
            {"interface_cidr":"127.0.0.1/30","peer_ipv4":"127.0.0.2"},
            {"interface_cidr":"0.0.0.0/30","peer_ipv4":"0.0.0.1"},
            {"peer_ipv4":ADDRESS},
            {"peer_ipv4":"192.168.240.0"},
            {"peer_ipv4":"192.168.240.3"},
            {"peer_ipv4":"192.168.240.4"},
            {"peer_ipv4":"192.168.240.02"},
            {"peer_ipv4":"192.168.240.2 "},
            {"peer_ipv4":"::ffff:192.168.240.2"},
            {"peer_ipv4":["192.168.240.2"]},
        ):
            with self.subTest(field=tuple(invalid)):
                with self.assertRaises(ValueError):
                    network._private_config(replace(exact, **invalid))
        with self.assertRaises(ValueError):
            network._private_config({"interface_name":DEVICE,"interface_index":17,
                                     "interface_cidr":CIDR,"peer_ipv4":PEER})


    def test_peer_is_exact_numeric_address_and_port_not_merely_same_subnet(self):
        config = network.EnrolledPrivateEndpoint(DEVICE, 17, "192.168.240.1/24", PEER)
        self.assertTrue(network._private_peer(config,(PEER,3021)))
        for peer in (
            ("192.168.240.3",3021), ("192.168.240.1",3021), ("192.168.240.0",3021),
            ("192.168.240.255",3021), ("127.0.0.1",3021), ("8.8.8.8",3021),
            ("192.168.240.02",3021), (PEER,0), (PEER,65536), (PEER,True),
            (PEER,"3021"), (PEER,3021,0,0), [PEER,3021], ("::ffff:"+PEER,3021),
        ):
            self.assertFalse(network._private_peer(config,peer))


@skipUnless(sys.platform == "linux" and ssl.HAS_TLSv1_3 and which("openssl"),
            "sealed Linux TLS fixture")
class PrivateEnrolledKernelRefusal(TestCase):
    setUpClass = classmethod(fixture.RealEnrolledPairing.setUpClass.__func__)
    setUp = fixture.RealEnrolledPairing.setUp
    digest = fixture.RealEnrolledPairing.digest
    server = fixture.RealEnrolledPairing.server
    approve = fixture.RealEnrolledPairing.approve
    client_for = fixture.RealEnrolledPairing.client_for
    connection = fixture.RealEnrolledPairing.connection
    wire = fixture.RealEnrolledPairing.wire
    open_listener = fixture.RealEnrolledPairing.open_listener

    def config(self, **overrides):
        return replace(network.EnrolledPrivateEndpoint(DEVICE, 17, CIDR, PEER), **overrides)

    def review(self, *, listener=None, config=None, **changes):
        return network.review_enrolled_private_endpoint(**(dict(
            enabled=True, confirmed=True, listener=listener if listener is not None else self.listener,
            endpoint=self.endpoint, phone=self.phone, fixed_port=self.port,
            trusted_name_binding=(self.host,(ADDRESS,)), desktop_tls=self.desk_tls,
            probe_tls=self.probe, expected_server_leaf_sha256=self.digest("primary"),
            expected_server_issuer_sha256=self.digest("server"),
            private_endpoint=config if config is not None else self.config()) | changes))

    def test_private_opt_in_never_falls_back_to_existing_loopback_listener(self):
        # Full enrolled TLS startup preconditions of the original loopback
        # listener are valid; different private mode must decline separately.
        for options in ({}, {"private_confirmed":1}, {"private_confirmed":False},
                        {"private_confirmed":True}):
            with self.subTest(options=options):
                original_name = self.listener.getsockname()
                self.assertIsNone(self.open_listener(private_endpoint=self.config(), **options))
                self.assertEqual(self.listener.getsockname(), original_name)
                self.assertIsNone(self.pairer._transport)
        self.assertIsNone(self.open_listener(private_confirmed=True))
        self.assertIsNone(self.pairer._transport)
        self.assertIsNone(self.review())
        host = self.open_listener()
        self.assertIsNotNone(host)  # unchanged independent loopback control
        self.addCleanup(host.close)

    def test_wrong_owner_name_ip_and_confirmation_refused_before_mount(self):
        for tweaks in (
            {"enabled":False},{"confirmed":1},{"confirmed":False},
            {"fixed_port":443},{"fixed_port":True},
            {"trusted_name_binding":None},
            {"trusted_name_binding":("wrong.test.invalid",(ADDRESS,))},
            {"trusted_name_binding":(self.host,(ADDRESS,PEER))},
            {"trusted_name_binding":(self.host,(PEER,))},
            {"expected_server_leaf_sha256":self.digest("rotated")},
            {"expected_server_issuer_sha256":self.digest("client")},
            {"config":self.config(interface_cidr="8.8.8.1/30",peer_ipv4="8.8.8.2")},
        ):
            with self.subTest(field=tuple(tweaks)):
                self.assertIsNone(self.review(**tweaks))
        self.assertEqual(self.listener.getsockname(), ("127.0.0.1",self.port))

    def test_wildcard_unlistening_and_non_tcp_sockets_remain_refused(self):
        self.assertTrue(_isolated(), "Never create a wildcard socket without sealed local routes")
        with closing(socket.socket(socket.AF_INET,socket.SOCK_STREAM)) as wildcard:
            wildcard.bind(("0.0.0.0",0))
            wildcard.listen(1)
            self.assertIsNone(self.review(listener=wildcard,fixed_port=wildcard.getsockname()[1]))
            self.assertIsNone(network._private_socket_snapshot(wildcard,wildcard.getsockname()[1],self.config()))
        with closing(socket.socket(socket.AF_INET,socket.SOCK_STREAM)) as unlistening:
            self.assertIsNone(network._private_socket_snapshot(unlistening,self.port,self.config()))
        with closing(socket.socket(socket.AF_INET,socket.SOCK_DGRAM)) as udp:
            udp.bind(("127.0.0.1",0))
            self.assertIsNone(network._private_socket_snapshot(udp,udp.getsockname()[1],self.config()))

    def unassigned_listener(self):
        self.assertTrue(_isolated(), "IP_FREEBIND fixture must never be outside sealed local namespace")
        sock = socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        self.addCleanup(sock.close)
        try:
            # Linux IP_FREEBIND: explicitly unassigned address, no packet or
            # network configuration; no claimed positive private binding.
            sock.setsockopt(socket.SOL_IP,getattr(socket,"IP_FREEBIND",15),1)
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b"lo\0")
            sock.bind((ADDRESS,self.port))
            sock.listen(1)
        except (OSError,AttributeError):
            self.skipTest("sealed kernel unavailable for safe IP_FREEBIND negative fixture")
        self.assertEqual(sock.getsockname(), (ADDRESS,self.port))
        self.assertEqual(sock.getsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,16).strip(b"\0"),b"lo")
        return sock

    def test_real_unassigned_private_address_and_pinned_loopback_are_not_private_proof(self):
        sock = self.unassigned_listener()
        # Even exact getsockname + actual device pin is insufficient. The
        # bound interface must be non-loopback and genuinely own this IPv4.
        for config in (self.config(), self.config(interface_name="lo",interface_index=1)):
            self.assertIsNone(network._private_socket_snapshot(sock,self.port,config))
            self.assertIsNone(self.review(listener=sock,config=config))
        self.assertIsNone(self.open_listener(listener=sock,private_endpoint=self.config(),
                     private_confirmed=True,history_confirmed=True, trusted_name_binding=(self.host,(ADDRESS,))))
        self.assertIsNone(self.pairer._transport)
        self.assertEqual(sock.getsockname(), (ADDRESS,self.port))

    def test_actual_wrong_source_connected_tcp_cannot_be_promoted_to_private_peer(self):
        self.assertTrue(_isolated())
        with closing(socket.create_connection(("127.0.0.1",self.port),timeout=2)) as client:
            conn, peer = self.listener.accept()
            with closing(conn):
                self.assertEqual(peer, client.getsockname())
                self.assertEqual(conn.getpeername()[0],"127.0.0.1")
                namespace = network._private_namespace(conn)
                if namespace is None:
                    self.skipTest("kernel namespace cookie proof unavailable")
                # Match a genuine live socket namespace and listener identity
                # while the actual connected TCP local/peer address remains
                # loopback. No fake acceptor or accepted socket is used.
                identity = network._socket_snapshot(self.listener,self.port) + namespace
                self.assertIsNone(network._private_connection_snapshot(conn,self.port,self.config(),identity))
                self.assertFalse(network._private_peer(self.config(),peer))

    def test_inherited_fd_from_another_sealed_namespace_fails_namespace_proof(self):
        self.assertTrue(_isolated())
        if not which("unshare"):
            self.skipTest("disposable nested network namespace tool unavailable")
        original = network._private_namespace(self.listener)
        if original is None:
            self.skipTest("kernel namespace cookie unavailable")
        # The exact old FD is inherited from this already sealed namespace
        # into a second disposable namespace. Neither has an external route;
        # the child's only socket operation is an unbound namespace probe.
        script = """
import os, socket, sys
import mobile_enrolled_phone_loopback as network
assert os.readlink('/proc/self/ns/net') != sys.argv[2]
assert not open('/proc/self/net/route').read().splitlines()[1:]
assert all(r.split()[-1]=='lo' for r in open('/proc/self/net/ipv6_route').read().splitlines())
with socket.socket(fileno=int(sys.argv[1])) as inherited:
    assert network._private_namespace(inherited) is None
"""
        result = run(("unshare","-Urn",sys.executable,"-B","-c",script,
                      str(self.listener.fileno()),os.readlink("/proc/self/ns/net")),
                     pass_fds=(self.listener.fileno(),),capture_output=True,timeout=5)
        if result.returncode and (b"unshare:" in result.stderr and b"Operation not permitted" in result.stderr):
            self.skipTest("nested disposable network namespace creation unavailable")
        self.assertEqual(result.returncode,0)
        self.assertEqual(network._private_namespace(self.listener),original)

    def test_synthetic_inventory_cannot_promote_real_wrong_device_socket(self):
        sock = self.unassigned_listener()
        config = self.config()
        # The only substituted input is a read-only inventory observation. All
        # socket/device/transport checks still use the actual kernel. A good
        # inventory claim cannot change the real socket's loopback pin.
        with patch.object(network, "_local_inventory", return_value=(17,IPv4Interface(CIDR))):
            self.assertIsNone(network._private_socket_snapshot(sock,self.port,config))
            self.assertIsNone(self.review(listener=sock,config=config))
        # Interface disappeared, moved index, or changed primary address:
        # fail closed in the same genuine wrong-device negative fixture.
        for seen in ((18,IPv4Interface(CIDR)), (17,IPv4Interface("192.168.241.1/30"))):
            with patch.object(network, "_local_inventory", return_value=seen):
                self.assertIsNone(network._private_socket_snapshot(sock,self.port,config))

if __name__ == "__main__":
    from unittest import main
    main()
