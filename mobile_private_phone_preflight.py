"""Offline preflight for a *proposed* private-network phone endpoint.

Inputs are trusted operator configuration/inventory, not request headers or
browser input. The installed first-party listener still binds only to literal
loopback. This module neither probes nor configures network interfaces, starts
listeners, resolves names, alters trust stores, nor reads the application's data.
A generated result is planning evidence, not permission to enable LAN ingress.
"""
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import os
from pathlib import Path
import re
import ssl
import stat
import sys


_PRIVATE = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_ORIGIN = re.compile(r"https://([a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_DNS_TAIL = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)")
_MAX_TLS_FILE_BYTES = 256 * 1024
_MAX_HANDSHAKE_BYTES = 1024 * 1024
_MAX_HANDSHAKE_STEPS = 32
_WINDOWS = sys.platform == "win32"
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class PrivatePhonePreflightError(ValueError):
    """A fixed reason code; never includes paths, OpenSSL output, or key data."""


@dataclass(frozen=True)
class PrivatePhonePreflight:
    address: str
    origin: str
    tls_hostname: str
    port: int
    local_tls_version: str
    local_leaf_sha256: str
    # These cannot be proved by inventory and a local in-memory handshake.
    current_loopback_listener_phone_reachable: bool = False
    physical_phone_route_verified: bool = False
    physical_phone_tls_trust_verified: bool = False


def _private_address(value):
    try:
        if type(value) is not str or len(value) > 15:
            raise ValueError
        address = IPv4Address(value)
        if str(address) != value:
            raise ValueError
    except ValueError:
        raise PrivatePhonePreflightError("numeric_private_ipv4_required") from None
    if not any(address in subnet for subnet in _PRIVATE):
        raise PrivatePhonePreflightError("rfc1918_address_required")
    return address


def _check_interface(address, inventory):
    if type(inventory) is not tuple or not 1 <= len(inventory) <= 64:
        raise PrivatePhonePreflightError("trusted_ipv4_interfaces_required")
    try:
        interfaces = []
        for entry in inventory:
            if type(entry) is not str or len(entry) > 18:
                raise ValueError
            interface = IPv4Interface(entry)
            if str(interface) != entry:
                raise ValueError
            if interface.ip == address:
                interfaces.append(interface)
    except ValueError:
        raise PrivatePhonePreflightError("invalid_trusted_interface") from None
    if len(interfaces) != 1:
        raise PrivatePhonePreflightError("private_interface_missing_or_ambiguous")
    network = interfaces[0].network
    if (network.prefixlen > 30 or address in (network.network_address, network.broadcast_address)
            or not any(network.subnet_of(subnet) for subnet in _PRIVATE)):
        raise PrivatePhonePreflightError("private_interface_not_phone_host_subnet")


def _check_origin(origin, address, trusted_name_binding):
    match = _ORIGIN.fullmatch(origin) if type(origin) is str and len(origin) <= 268 else None
    if match is None:
        raise PrivatePhonePreflightError("canonical_https_origin_required")
    host, raw_port = match.groups()
    port = int(raw_port) if raw_port is not None else 443
    if port > 65535 or raw_port == "443":
        raise PrivatePhonePreflightError("canonical_https_origin_required")
    try:
        origin_ip = IPv4Address(host)
    except ValueError:
        origin_ip = None
    if origin_ip is not None:
        if origin_ip != address or str(origin_ip) != host:
            raise PrivatePhonePreflightError("origin_ip_does_not_match_interface")
        if trusted_name_binding is not None:
            raise PrivatePhonePreflightError("unexpected_name_binding_for_literal_ip")
    else:
        labels = host.split(".")
        if (len(labels) < 2 or any(not _DNS_LABEL.fullmatch(label) for label in labels)
                or labels[-1] == "localhost" or _NUMERIC_DNS_TAIL.fullmatch(labels[-1])):
            raise PrivatePhonePreflightError("unambiguous_dns_name_required")
        # This is one exact owner pin, not a DNS resolution (which could then
        # change), and not permission to assume a phone agrees with it.
        if (type(trusted_name_binding) is not tuple or len(trusted_name_binding) != 2
                or type(trusted_name_binding[0]) is not str or trusted_name_binding[0] != host
                or type(trusted_name_binding[1]) is not tuple or len(trusted_name_binding[1]) != 1
                or type(trusted_name_binding[1][0]) is not str
                or trusted_name_binding[1][0] != str(address)):
            raise PrivatePhonePreflightError("exact_private_name_binding_required")
    return host, port


def _asset_snapshot(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE
            or info.st_nlink != 1 or not 1 <= info.st_size <= _MAX_TLS_FILE_BYTES):
        raise PrivatePhonePreflightError("bounded_regular_tls_asset_required")
    return info


def _asset_path(value):
    try:
        if not isinstance(value, (str, Path)):
            raise ValueError
        path = Path(value)
        if not path.is_absolute() or path != path.resolve(strict=True):
            raise ValueError
        code_root = Path(__file__).resolve().parent
        if code_root == path or code_root in path.parents:
            raise ValueError
        return path, _asset_snapshot(path)
    except PrivatePhonePreflightError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise PrivatePhonePreflightError("absolute_local_tls_asset_required") from None


def _check_key_permissions(path, info, verify_private_key_file):
    if _WINDOWS:
        # File mode is not a Windows ACL. This must be a trusted, separate,
        # native verification of the exact path, never a frontend checkbox.
        try:
            if callable(verify_private_key_file) and verify_private_key_file(path) is True:
                return
        except Exception:
            pass
        raise PrivatePhonePreflightError("windows_private_tls_key_acl_not_verified")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise PrivatePhonePreflightError("tls_key_not_private_to_local_owner")


def _fingerprint_stat(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _exact_peer_san(peer, hostname):
    try:
        address = IPv4Address(hostname)
    except ValueError:
        # DNS comparison is ASCII case-insensitive; no wildcard expansion
        # even if OpenSSL would have accepted the wildcard. CN isn't a SAN.
        return any(kind == "DNS" and value.lower() == hostname
                   for kind, value in peer.get("subjectAltName", ()))
    for kind, value in peer.get("subjectAltName", ()):
        if kind == "IP Address":
            try:
                if IPv4Address(value) == address:
                    return True
            except ValueError:
                continue
    return False


def _verified_handshake(server_context, client_context, hostname):
    incoming_client, outgoing_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    incoming_server, outgoing_server = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(incoming_client, outgoing_client, server_hostname=hostname)
    server = server_context.wrap_bio(incoming_server, outgoing_server, server_side=True)
    sides = ((client, outgoing_client, incoming_server), (server, outgoing_server, incoming_client))
    complete, transferred = [False, False], 0
    for _ in range(_MAX_HANDSHAKE_STEPS):
        for index, (peer, outgoing, recipient) in enumerate(sides):
            if not complete[index]:
                try:
                    peer.do_handshake()
                    complete[index] = True
                except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                    pass
            if outgoing.pending:
                transferred += outgoing.pending
                if transferred > _MAX_HANDSHAKE_BYTES:
                    raise PrivatePhonePreflightError("local_tls_handshake_budget_exceeded")
                recipient.write(outgoing.read())
        if all(complete):
            metadata, chain_leaf = client.getpeercert(), client.getpeercert(binary_form=True)
            if not metadata or not chain_leaf or not _exact_peer_san(metadata, hostname):
                raise PrivatePhonePreflightError("exact_tls_subject_alt_name_required")
            version = client.version()
            if version not in ("TLSv1.2", "TLSv1.3"):
                raise PrivatePhonePreflightError("tls_version_not_supported")
            return version, sha256(chain_leaf).hexdigest()
    raise PrivatePhonePreflightError("local_tls_handshake_budget_exceeded")


def preflight_private_phone_transport(
    *, enabled=False, address=None, origin=None, trusted_ipv4_interfaces=(),
    trusted_name_binding=None, cert_file=None, key_file=None, ca_file=None,
    verify_private_key_file=None,
):
    """Validate an owner proposal and prove its TLS identity without sockets.

    The caller supplies trusted CIDRs such as ("192.168.3.20/24",). With a DNS
    origin, it also supplies the exact inventoried name and singleton address
    tuple, e.g. ("agent.home.arpa", ("192.168.3.20",)). The CA file is the
    proposed client's trust bundle; normal OpenSSL chain, purpose, date and
    hostname checks apply before the stricter exact SAN check. LAN route,
    phone trust store, network isolation and listener policy are separate gates.
    """
    if enabled is not True:
        return None
    private = _private_address(address)
    _check_interface(private, trusted_ipv4_interfaces)
    host, port = _check_origin(origin, private, trusted_name_binding)
    cert, cinfo = _asset_path(cert_file)
    key, kinfo = _asset_path(key_file)
    ca, ainfo = _asset_path(ca_file)
    key_identity = (kinfo.st_dev, kinfo.st_ino)
    if any((info.st_dev, info.st_ino) == key_identity for info in (cinfo, ainfo)):
        raise PrivatePhonePreflightError("separate_tls_key_required")
    _check_key_permissions(key, kinfo, verify_private_key_file)

    try:
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.minimum_version = ssl.TLSVersion.TLSv1_2
        # Do not prompt for credentials or receive a password from a request.
        server.load_cert_chain(cert, key, password=lambda: "")
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        client.verify_mode = ssl.CERT_REQUIRED
        client.check_hostname = True
        client.hostname_checks_common_name = False
        client.load_verify_locations(cafile=ca)
        tls_version, leaf_sha256 = _verified_handshake(server, client, host)
        for path, initial in ((cert, cinfo), (key, kinfo), (ca, ainfo)):
            if _fingerprint_stat(_asset_snapshot(path)) != _fingerprint_stat(initial):
                raise PrivatePhonePreflightError("tls_assets_changed_during_preflight")
    except PrivatePhonePreflightError:
        raise
    except (OSError, ValueError):
        raise PrivatePhonePreflightError("local_tls_identity_not_verified") from None
    return PrivatePhonePreflight(str(private), origin, host, port, tls_version, leaf_sha256)
