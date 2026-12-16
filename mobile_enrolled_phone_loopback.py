"""Read-only preflight for one optional enrolled loopback TLS endpoint.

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
from hashlib import sha256
from hmac import compare_digest
from ipaddress import IPv4Address
import os
import socket
from socket import socket as _Socket
import ssl
import stat
import sys

from mobile_coordinator_device_proof import _issuer as _desktop_client_root
from mobile_enrolled_phone_identity import (
    PhoneListenerTrustProfile, _SHA, approve_enrolled_phone_listener,
)
from mobile_private_phone_preflight import _check_origin, _verified_handshake
from mobile_readonly_protocol import TrustedMobileEndpoint


_LOOPBACK = "127.0.0.1"


def _socket_snapshot(listener, port):
    if (not all(hasattr(socket, option) for option in ("SO_ACCEPTCONN", "SO_PROTOCOL", "SO_REUSEPORT"))
            or type(listener) is not _Socket or listener.family != socket.AF_INET
            or listener.getsockname() != (_LOOPBACK, port)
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
