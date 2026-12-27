"""Independent phone/native-client half of the enrolled desktop TLS preflight.

Trusted local caller supplies the selected handset enrollment and independently
obtained desktop server leaf/issuer digests, name-to-address binding and exact
private peer addresses *before* connecting. No first-use trust, DNS lookup,
socket creation, I/O, key loading, browser extension or trust-store mutation.
The caller exclusively owns the strict client context, unchanged throughout
the handshake. The result is one observed native TLS peer, never an HTTP or
history grant, not proof of mobile OS/browser trust or of a physical phone.
"""
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from ipaddress import IPv4Address
import os
import socket
import ssl
from time import time

from mobile_enrolled_phone_identity import EnrolledPhonePin, _SHA, _valid
from mobile_private_phone_preflight import _check_origin, _exact_peer_san, _private_address


@dataclass(frozen=True, slots=True, repr=False)
class EnrolledDesktopPeerPin:
    """Out-of-band phone-side configuration, not host output or HTTP input."""

    enrollment: EnrolledPhonePin
    server_ipv4: str
    phone_ipv4: str
    trusted_name_binding: tuple
    server_leaf_sha256: str
    server_issuer_sha256: str


@dataclass(frozen=True, slots=True)
class NativePhonePeerEvidence:
    """Read-only observation; even a private socket proves no phone UI."""

    route: str  # loopback_rehearsal | exact_private_ipv4
    observed_tls_version: str = "TLSv1.3"
    physical_phone_tls_trust_verified: bool = False
    physical_phone_route_verified: bool = False
    browser_origin_verified: bool = False


def _strict_client_root(context):
    if (type(context) is not ssl.SSLContext or context.protocol != ssl.PROTOCOL_TLS_CLIENT
            or context.minimum_version != ssl.TLSVersion.TLSv1_3
            or context.maximum_version not in (ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.MAXIMUM_SUPPORTED)
            or context.verify_mode != ssl.CERT_REQUIRED or context.check_hostname is not True
            or context.hostname_checks_common_name is not False or context.keylog_filename is not None
            or context.post_handshake_auth or context.cert_store_stats().get("x509") != 1
            or context.cert_store_stats().get("x509_ca") != 1):
        return None
    roots = context.get_ca_certs(binary_form=True)
    if len(roots) != 1 or type(roots[0]) is not bytes or not roots[0]:
        return None
    return sha256(roots[0]).hexdigest()


def _selection(pin, rehearsal):
    if type(pin) is not EnrolledDesktopPeerPin or not _valid(pin.enrollment):
        return None
    if (type(rehearsal) is not bool or any(type(value) is not str or not _SHA.fullmatch(value)
            for value in (pin.server_leaf_sha256, pin.server_issuer_sha256))
            or len({pin.server_leaf_sha256, pin.server_issuer_sha256,
                    pin.enrollment.client_sha256, pin.enrollment.issuer_sha256}) != 4):
        return None
    if rehearsal:
        # Only this literal fixture peer can be labeled a loopback observation.
        if (pin.server_ipv4, pin.phone_ipv4) != ("127.0.0.1", "127.0.0.1"):
            return None
        server, client = IPv4Address("127.0.0.1"), IPv4Address("127.0.0.1")
        route = "loopback_rehearsal"
    else:
        server, client = _private_address(pin.server_ipv4), _private_address(pin.phone_ipv4)
        if server == client:
            return None
        route = "exact_private_ipv4"
    host, port = _check_origin(pin.enrollment.origin, server, pin.trusted_name_binding)
    if (port == 443 or pin.enrollment.origin != f"https://{host}:{port}" or "." not in host):
        return None
    return (host, port, str(server), str(client), route)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class _NativePeerCheck:
    _pin: EnrolledDesktopPeerPin
    _context: ssl.SSLContext
    _selected: tuple
    _root: str
    _pid: int

    def verify(self, connection):
        """Read an actual already-completed, fresh, exact connection.

        Reject changed trust, alias, wildcard-only cert, CN, unexpected route,
        other context, unverified/failed TLS or a non-client-side socket.
        Call this on every relevant native TLS connection before sending any
        private HTTP data; never project the result into browser authority.
        """
        try:
            host, port, address, client, route = self._selected
            if (os.getpid() != self._pid or type(connection) is not ssl.SSLSocket
                    or connection.context is not self._context or connection.server_side is not False
                    or connection.family != socket.AF_INET or connection.type != socket.SOCK_STREAM
                    or connection.fileno() < 0 or connection.version() != "TLSv1.3"
                    or connection.session_reused is not False
                    or connection.server_hostname != host
                    or connection.selected_alpn_protocol() not in (None, "http/1.1")
                    or connection.getpeername() != (address, port)
                    or connection.getsockname()[0] != client or connection.getsockname()[1] <= 0
                    or _strict_client_root(self._context) != self._root):
                return None
            cert = connection.getpeercert()
            der = connection.getpeercert(binary_form=True)
            current = time()
            if (not cert or type(der) is not bytes or not 1 <= len(der) <= 65536
                    or not compare_digest(sha256(der).hexdigest(), self._pin.server_leaf_sha256)
                    or not _exact_peer_san(cert, host)
                    or not ssl.cert_time_to_seconds(cert["notBefore"]) <= current
                        < ssl.cert_time_to_seconds(cert["notAfter"])
                    or connection.getpeername() != (address, port)
                    or _strict_client_root(self._context) != self._root):
                return None
            return NativePhonePeerEvidence(route)
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError, KeyError):
            return None


def prepare_enrolled_desktop_peer(*, enabled=False, confirmed=False, expected=None,
                                  client_tls=None, loopback_rehearsal=False):
    """Native-only explicit preparation before the exact client's handshake.

    It does not create, inspect or edit a socket. The client context belongs to
    the local trusted reader and must not be mutated after this preflight.
    Phone OS trust, secure certificate enrollment on a genuine handset and
    subsequent browser requests remain separate gates even on success.
    """
    if enabled is not True or confirmed is not True:
        return None
    try:
        selected = _selection(expected, loopback_rehearsal)
        root = _strict_client_root(client_tls)
        if selected is None or root is None or not compare_digest(root, expected.server_issuer_sha256):
            return None
        return _NativePeerCheck(expected, client_tls, selected, root, os.getpid())
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError):
        return None
