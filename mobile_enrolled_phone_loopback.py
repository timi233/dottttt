"""Read-only preflight for an enrolled loopback or exact private TLS candidate.

The trusted operator already selected the DNS mapping, exact non-default port,
server pins and role trust contexts. It supplies an actual, already-listening
socket and an existing separately reviewed phone TLS profile. This module
never binds, listens, accepts, connects, resolves DNS, reads key files, creates
an endpoint, or changes the default listener. The proof client is a dedicated
native TLS probe; its credentials need not be those of the actual handset.

A positive result verifies the selected TLS server identity through MemoryBIO
on the exact loaded context and the Linux kernel's live socket binding.
Non-Linux platforms and kernels without the required socket readback remain
inert; there is no weaker fallback. This preflight does not
authorize a request, confirm the committed enrollment epoch, attest handset
trust, enforce received SNI on real connections or remain valid after drift.
Keep these contexts/socket under the caller's exclusive trusted lifecycle.
"""
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
from ipaddress import IPv4Address, IPv4Interface
import os
import platform
import socket
from socket import socket as _Socket
import ssl
import stat
import sys

from mobile_coordinator_device_proof import _issuer as _desktop_client_root
from mobile_enrolled_phone_identity import (
    PhoneListenerTrustProfile, _SHA, approve_enrolled_phone_listener,
)
from mobile_private_phone_network import _NAME, _local_inventory
from mobile_private_phone_preflight import _check_interface, _check_origin, _private_address, _verified_handshake
from mobile_readonly_protocol import TrustedMobileEndpoint


_LOOPBACK = "127.0.0.1"


def _socket_snapshot(listener, port, *, address=_LOOPBACK):
    if (not all(hasattr(socket, option) for option in ("SO_ACCEPTCONN", "SO_PROTOCOL", "SO_REUSEPORT"))
            or type(listener) is not _Socket or listener.family != socket.AF_INET
            or listener.getsockname() != (address, port)
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT)
            or listener.getsockopt(socket.SOL_SOCKET, socket.SO_PROTOCOL) != socket.IPPROTO_TCP):
        return None
    fd = listener.fileno()
    info = os.fstat(fd)
    return (fd, info.st_dev, info.st_ino) if stat.S_ISSOCK(info.st_mode) else None


def _probe_root(probe):
    if (type(probe) is not ssl.SSLContext or probe.protocol != ssl.PROTOCOL_TLS_CLIENT
            or probe.verify_mode != ssl.CERT_REQUIRED or probe.check_hostname is not True
            or probe.hostname_checks_common_name is not False
            or probe.minimum_version != ssl.TLSVersion.TLSv1_3 or probe.keylog_filename is not None
            or probe.post_handshake_auth or probe.cert_store_stats()["x509"] != 1):
        return None
    roots = probe.get_ca_certs(binary_form=True)
    return roots[0] if len(roots) == 1 else None


def _profile_matches(phone, desktop_tls, probe_tls, expected_server_issuer):
    if type(phone._issuer) is not bytes or phone._context is desktop_tls or phone._context is probe_tls:
        return False
    approved = approve_enrolled_phone_listener(
        enabled=True, confirmed=True, expected=phone._pin, tls_context=phone._context,
        desktop_issuer_sha256=phone._desktop_issuer_sha256)
    desktop = _desktop_client_root(desktop_tls)
    server = _probe_root(probe_tls)
    if approved is None or approved._issuer != phone._issuer or desktop is None or server is None:
        return False
    desk_sha = sha256(desktop).hexdigest()
    return (compare_digest(desk_sha, phone._desktop_issuer_sha256)
            and compare_digest(sha256(server).hexdigest(), expected_server_issuer)
            and len({server, desktop, phone._issuer}) == 3)


def verify_enrolled_loopback_endpoint(*, enabled=False, confirmed=False, listener=None,
                                     endpoint=None, phone=None, fixed_port=None,
                                     trusted_name_binding=None, desktop_tls=None, probe_tls=None,
                                     expected_server_leaf_sha256=None, expected_server_issuer_sha256=None):
    """Check the exact pre-existing optional binding and loaded server cert.

    trusted_name_binding must be the independently selected singleton
    (dns_name, ("127.0.0.1",)), not DNS discovery or an HTTP header. expected
    digests are obtained out of band and never learned from this handshake.
    The port is explicitly configured and also explicitly in the HTTPS
    authority; this helper does not support an implicit/default port or zero.
    """
    if (sys.platform != "linux" or enabled is not True or confirmed is not True
            or type(phone) is not PhoneListenerTrustProfile or type(endpoint) is not TrustedMobileEndpoint
            or type(fixed_port) is not int or not 1 <= fixed_port <= 65535 or fixed_port == 443
            or not all(type(value) is str and _SHA.fullmatch(value)
                       for value in (expected_server_leaf_sha256, expected_server_issuer_sha256))
            or expected_server_leaf_sha256 == expected_server_issuer_sha256):
        return False
    try:
        hostname, port = _check_origin(endpoint.origin, IPv4Address(_LOOPBACK), trusted_name_binding)
        if (port != fixed_port or endpoint.origin != phone._pin.origin
                or endpoint.origin != f"https://{hostname}:{fixed_port}" or "." not in hostname):
            return False
        before = _socket_snapshot(listener, port)
        if before is None or not _profile_matches(phone, desktop_tls, probe_tls, expected_server_issuer_sha256):
            return False
        version, leaf = _verified_handshake(phone._context, probe_tls, hostname)
        return (version == "TLSv1.3" and compare_digest(leaf, expected_server_leaf_sha256)
                and _socket_snapshot(listener, port) == before
                and _profile_matches(phone, desktop_tls, probe_tls, expected_server_issuer_sha256))
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
        return False


@dataclass(frozen=True, slots=True, repr=False)
class EnrolledPrivateEndpoint:
    """Trusted owner's exact proposed interface and single client source IP.

    This source-only pilot never configures an interface, binds, resolves DNS,
    or trusts an HTTP or browser-supplied address. The existing listener must
    have been independently and exclusively provisioned by trusted local code.
    """
    interface_name: str
    interface_index: int
    interface_cidr: str
    peer_ipv4: str


@dataclass(frozen=True, slots=True, repr=False)
class EnrolledPrivateEndpointReview:
    interface_name: str
    interface_index: int
    interface_cidr: str
    peer_ipv4: str
    origin: str
    port: int
    server_leaf_sha256: str
    server_issuer_sha256: str
    phone_leaf_sha256: str
    phone_issuer_sha256: str
    _identity: tuple = field(repr=False)
    _contexts: tuple = field(repr=False)


def _private_config(config):
    """Canonical small RFC1918 subnet, distinct usable exact peer."""
    if (type(config) is not EnrolledPrivateEndpoint or type(config.interface_name) is not str
            or not _NAME.fullmatch(config.interface_name) or config.interface_name == "lo"
            or type(config.interface_index) is not int or not 1 <= config.interface_index <= 2**31 - 1
            or type(config.interface_cidr) is not str or not 1 <= len(config.interface_cidr) <= 18):
        raise ValueError("invalid exact private enrolled interface")
    interface = IPv4Interface(config.interface_cidr)
    peer = _private_address(config.peer_ipv4)
    if str(interface) != config.interface_cidr or not 24 <= interface.network.prefixlen <= 30:
        raise ValueError("invalid exact private enrolled subnet")
    local = _private_address(str(interface.ip))
    _check_interface(local, (str(interface),))
    if peer not in interface.network or peer in (local, interface.network.network_address,
                                                  interface.network.broadcast_address):
        raise ValueError("invalid exact private enrolled peer")
    return interface, peer


def _private_namespace(sock):
    """Kernel-specific socket namespace cookie must agree with this thread.

    SO_NETNS_COOKIE is Linux UAPI asm-generic value 71 on the two supported
    native architectures. Do not guess option numbers on other architectures
    or fall back to name/address alone. The new UDP probe is unbound and never
    connected; it cannot transmit or accept traffic.
    """
    if sys.platform != "linux":
        return None
    option = getattr(socket, "SO_NETNS_COOKIE", None)
    if option is None and platform.machine() in ("x86_64", "aarch64"):
        option = 71
    if option is None:
        return None
    before = os.stat("/proc/thread-self/ns/net")
    actual = sock.getsockopt(socket.SOL_SOCKET, option, 8)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        native = probe.getsockopt(socket.SOL_SOCKET, option, 8)
    after = os.stat("/proc/thread-self/ns/net")
    identity = before.st_dev, before.st_ino
    if ((after.st_dev, after.st_ino) != identity or len(actual) != 8 or actual == b"\0" * 8
            or not compare_digest(actual, native)):
        return None
    return (*identity, actual)


def _private_device(sock, config):
    # The numeric index readback is mandatory as well as the device name.
    # Older Linux/Python combinations without both options remain inert.
    if not all(hasattr(socket, name) for name in ("SO_BINDTODEVICE", "SO_BINDTOIFINDEX")):
        return False
    name = sock.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 16)
    return (name.split(b"\0", 1)[0] == config.interface_name.encode("ascii")
            and sock.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTOIFINDEX) == config.interface_index)


def _private_socket_snapshot(listener, port, config):
    try:
        interface, _ = _private_config(config)
        if _local_inventory(config.interface_name) != (config.interface_index, interface):
            return None
        identity = _socket_snapshot(listener, port, address=str(interface.ip))
        if identity is None or not _private_device(listener, config):
            return None
        namespace = _private_namespace(listener)
        if namespace is None or _local_inventory(config.interface_name) != (config.interface_index, interface):
            return None
        return (*identity, *namespace)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
        return None


def _private_peer(config, peer):
    if (type(peer) is not tuple or len(peer) != 2 or type(peer[0]) is not str
            or type(peer[1]) is not int or not 1 <= peer[1] <= 65535):
        return False
    try:
        _, desired = _private_config(config)
        return peer[0] == str(desired)
    except (ValueError, TypeError, AttributeError):
        return False


def _private_connection_snapshot(conn, port, config, identity):
    try:
        interface, _ = _private_config(config)
        if (type(conn) not in (_Socket, ssl.SSLSocket) or conn.family != socket.AF_INET
                or conn.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or conn.getsockopt(socket.SOL_SOCKET, socket.SO_PROTOCOL) != socket.IPPROTO_TCP
                or conn.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
                or conn.getsockname() != (str(interface.ip), port)
                or not _private_peer(config, conn.getpeername())
                or not _private_device(conn, config)):
            return None
        namespace = _private_namespace(conn)
        if namespace is None or namespace != identity[3:]:
            return None
        fd = conn.fileno()
        info = os.fstat(fd)
        return (fd, info.st_dev, info.st_ino, conn.getpeername()) if stat.S_ISSOCK(info.st_mode) else None
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
        return None


def review_enrolled_private_endpoint(*, enabled=False, confirmed=False, listener=None,
                                     endpoint=None, phone=None, fixed_port=None,
                                     trusted_name_binding=None, desktop_tls=None, probe_tls=None,
                                     expected_server_leaf_sha256=None, expected_server_issuer_sha256=None,
                                     private_endpoint=None):
    """Read-only local evidence, never a capability to mount or reach a phone.

    Positive review requires the actual pre-provisioned device-bound socket,
    exact independent DNS/SAN and server/role pins, and current interface.
    No caller-provided verdict or guessed handset reachability is accepted.
    """
    if (sys.platform != "linux" or enabled is not True or confirmed is not True
            or type(phone) is not PhoneListenerTrustProfile or type(endpoint) is not TrustedMobileEndpoint
            or type(fixed_port) is not int or not 1 <= fixed_port <= 65535 or fixed_port == 443
            or not all(type(value) is str and _SHA.fullmatch(value)
                       for value in (expected_server_leaf_sha256, expected_server_issuer_sha256))
            or expected_server_leaf_sha256 == expected_server_issuer_sha256):
        return None
    try:
        interface, peer = _private_config(private_endpoint)
        hostname, port = _check_origin(endpoint.origin, interface.ip, trusted_name_binding)
        if (port != fixed_port or endpoint.origin != phone._pin.origin
                or endpoint.origin != f"https://{hostname}:{fixed_port}" or "." not in hostname
                or trusted_name_binding != (hostname, (str(interface.ip),))):
            return None
        identity = _private_socket_snapshot(listener, port, private_endpoint)
        if identity is None or not _profile_matches(phone, desktop_tls, probe_tls, expected_server_issuer_sha256):
            return None
        version, leaf = _verified_handshake(phone._context, probe_tls, hostname)
        if (version != "TLSv1.3" or not compare_digest(leaf, expected_server_leaf_sha256)
                or _private_socket_snapshot(listener, port, private_endpoint) != identity
                or not _profile_matches(phone, desktop_tls, probe_tls, expected_server_issuer_sha256)):
            return None
        return EnrolledPrivateEndpointReview(private_endpoint.interface_name, private_endpoint.interface_index,
            str(interface), str(peer), endpoint.origin, port, expected_server_leaf_sha256,
            expected_server_issuer_sha256, phone._pin.client_sha256, phone._pin.issuer_sha256,
            identity, (endpoint, phone, desktop_tls, probe_tls))
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class _PrivateEnrolledBinding:
    config: EnrolledPrivateEndpoint
    review: EnrolledPrivateEndpointReview
    trusted_name_binding: tuple

    def current(self, listener, *, verify_tls=False):
        r = self.review
        endpoint, phone, desktop_tls, probe_tls = r._contexts
        try:
            if (_private_socket_snapshot(listener, r.port, self.config) != r._identity
                    or not _profile_matches(phone, desktop_tls, probe_tls, r.server_issuer_sha256)):
                return False
            if verify_tls:
                fresh = review_enrolled_private_endpoint(enabled=True, confirmed=True, listener=listener,
                    endpoint=endpoint, phone=phone, fixed_port=r.port, trusted_name_binding=self.trusted_name_binding,
                    desktop_tls=desktop_tls, probe_tls=probe_tls, expected_server_leaf_sha256=r.server_leaf_sha256,
                    expected_server_issuer_sha256=r.server_issuer_sha256, private_endpoint=self.config)
                return fresh == r
            return True
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
            return False

    def permits_peer(self, peer):
        return _private_peer(self.config, peer)

    def connected(self, conn):
        return _private_connection_snapshot(conn, self.review.port, self.config, self.review._identity)
