"""Explicit, owner-provisioned Linux private-interface binding for the phone host.

There is no listener, discovery of credentials, DNS lookup, route change or
OS configuration here. Trusted caller opts in with one existing interface,
address/prefix, HTTPS authority, and bounded source subnet. Native proof is
required; unsupported or restricted systems keep the independent loopback path.
"""
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path
import re
import socket
import ssl
import struct
import sys

from mobile_private_phone_preflight import (
    PrivatePhonePreflightError, _asset_path, _asset_snapshot, _check_key_permissions,
    _fingerprint_stat, _verified_handshake, preflight_private_phone_transport,
)
from mobile_readonly_protocol import TrustedMobileEndpoint


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")
_SIOCGIFFLAGS = 0x8913
_SIOCGIFADDR = 0x8915
_SIOCGIFNETMASK = 0x891B
_IFF_UP = 0x1
_IFF_LOOPBACK = 0x8
_IFF_RUNNING = 0x40
_MIN_CLIENT_PREFIX = 24


@dataclass(frozen=True, repr=False)
class PrivatePhoneNetwork:
    """Exact trusted local settings; never deserialize from CLI/HTTP/env."""
    interface_name: str
    interface_cidr: str
    client_cidr: str
    origin: str
    ca_file: str | Path
    trusted_name_binding: tuple | None = None


def _linux_device_option():
    if not sys.platform.startswith("linux") or not hasattr(socket, "SO_BINDTODEVICE"):
        raise PrivatePhonePreflightError("native_private_interface_binding_not_supported")
    return socket.SO_BINDTODEVICE


def _read_linux_interface(name):
    from fcntl import ioctl

    index = socket.if_nametoindex(name)
    template = struct.pack("16s24x", name.encode("ascii"))  # Linux ifreq; IPv4 sockaddr starts at byte 16.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        flags = struct.unpack_from("=H", ioctl(probe.fileno(), _SIOCGIFFLAGS, template), 16)[0]
        if flags & (_IFF_UP | _IFF_RUNNING | _IFF_LOOPBACK) != (_IFF_UP | _IFF_RUNNING):
            raise PrivatePhonePreflightError("approved_private_interface_not_up")

        def read_ipv4(call):
            reply = ioctl(probe.fileno(), call, template)
            if struct.unpack_from("=H", reply, 16)[0] != socket.AF_INET:
                raise PrivatePhonePreflightError("approved_interface_missing_ipv4")
            return IPv4Address(reply[20:24])

        address, mask = read_ipv4(_SIOCGIFADDR), read_ipv4(_SIOCGIFNETMASK)
        # ipaddress accepts wildcard inputs when parsing a netmask string;
        # reject those. Native interface masks must be contiguous high bits.
        bits = int(mask)
        zeros = ~bits & 0xffffffff
        if zeros & (zeros + 1):
            raise PrivatePhonePreflightError("approved_interface_invalid_netmask")
        interface = IPv4Interface((address, bits.bit_count()))
    if index < 1 or socket.if_nametoindex(name) != index:
        raise PrivatePhonePreflightError("approved_private_interface_changed")
    return index, interface


def _local_inventory(name):
    try:
        return _read_linux_interface(name)
    except PrivatePhonePreflightError:
        raise
    except (OSError, ValueError, struct.error):
        raise PrivatePhonePreflightError("approved_private_interface_could_not_be_verified") from None


def _configured_networks(config):
    try:
        if (type(config) is not PrivatePhoneNetwork or type(config.interface_name) is not str
                or not _NAME.fullmatch(config.interface_name) or type(config.interface_cidr) is not str
                or type(config.client_cidr) is not str or len(config.interface_cidr) > 18
                or len(config.client_cidr) > 18):
            raise ValueError
        interface = IPv4Interface(config.interface_cidr)
        clients = IPv4Network(config.client_cidr, strict=True)
        if (str(interface) != config.interface_cidr or str(clients) != config.client_cidr
                or clients.prefixlen < _MIN_CLIENT_PREFIX or not clients.subnet_of(interface.network)):
            raise ValueError
        excluded = {interface.ip, interface.network.network_address, interface.network.broadcast_address}
        if clients.num_addresses <= sum(addr in clients for addr in excluded):
            raise ValueError
    except ValueError:
        raise PrivatePhonePreflightError("exact_private_interface_and_bounded_clients_required") from None
    return interface, clients


def _load_checked_context(preflight, cert_file, key_file, ca_file):
    # Re-verify the actual in-memory context used by the listener, not just a
    # previous file path or a caller-provided fingerprint. Once loaded, later
    # path changes cannot mutate that SSLContext.
    cert, cinfo = _asset_path(cert_file)
    key, kinfo = _asset_path(key_file)
    ca, ainfo = _asset_path(ca_file)
    _check_key_permissions(key, kinfo, None)  # This candidate only supports native Linux permission proof.
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.set_alpn_protocols(["http/1.1"])
        tls.load_cert_chain(cert, key, password=lambda: "")
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.minimum_version = ssl.TLSVersion.TLSv1_2
        client.hostname_checks_common_name = False
        client.load_verify_locations(cafile=ca)
        _, actual_leaf = _verified_handshake(tls, client, preflight.tls_hostname)
        if actual_leaf != preflight.local_leaf_sha256:
            raise PrivatePhonePreflightError("private_tls_leaf_changed_after_preflight")
        for path, initial in ((cert, cinfo), (key, kinfo), (ca, ainfo)):
            if _fingerprint_stat(_asset_snapshot(path)) != _fingerprint_stat(initial):
                raise PrivatePhonePreflightError("private_tls_assets_changed_during_load")
    except PrivatePhonePreflightError:
        raise
    except (OSError, ValueError):
        raise PrivatePhonePreflightError("private_listener_tls_identity_not_verified") from None
    return tls


@dataclass(frozen=True, repr=False)
class _PrivatePhoneBinding:
    name: str
    index: int
    interface: IPv4Interface
    clients: IPv4Network
    endpoint: TrustedMobileEndpoint
    port: int
    device_option: int
    context: ssl.SSLContext

    @property
    def address(self):
        return str(self.interface.ip), self.port

    def _device_matches(self, listener):
        raw = listener.getsockopt(socket.SOL_SOCKET, self.device_option, 16)
        return raw.split(b"\0", 1)[0] == self.name.encode("ascii")

    def prepare_socket(self, listener):
        if (listener.family != socket.AF_INET or _local_inventory(self.name) != (self.index, self.interface)):
            raise PrivatePhonePreflightError("approved_private_interface_changed")
        try:
            listener.setsockopt(socket.SOL_SOCKET, self.device_option, self.name.encode("ascii") + b"\0")
            if not self._device_matches(listener):
                raise PrivatePhonePreflightError("native_socket_device_pin_not_verified")
        except OSError:
            raise PrivatePhonePreflightError("native_socket_device_pin_not_available") from None

    def still_ready(self, listener):
        try:
            return (listener.family == socket.AF_INET and listener.getsockname() == self.address
                    and self._device_matches(listener) and _local_inventory(self.name) == (self.index, self.interface))
        except (OSError, PrivatePhonePreflightError):
            return False

    def permits_peer(self, peer):
        try:
            if type(peer) is not tuple or len(peer) != 2 or type(peer[0]) is not str:
                return False
            address = IPv4Address(peer[0])
        except ValueError:
            return False
        return (str(address) == peer[0] and address in self.clients
                and address not in (self.interface.ip, self.interface.network.network_address,
                                    self.interface.network.broadcast_address))


def prepare_private_phone_network(*, config, cert_file, key_file):
    """Internal owner startup. Proves identity/device but does not bind."""
    option = _linux_device_option()
    interface, clients = _configured_networks(config)
    index, advertised = _local_inventory(config.interface_name)
    if advertised != interface:
        raise PrivatePhonePreflightError("approved_private_interface_cidr_mismatch")
    result = preflight_private_phone_transport(enabled=True, address=str(interface.ip), origin=config.origin,
        trusted_ipv4_interfaces=(str(advertised),), trusted_name_binding=config.trusted_name_binding,
        cert_file=cert_file, key_file=key_file, ca_file=config.ca_file)
    context = _load_checked_context(result, cert_file, key_file, config.ca_file)
    return _PrivatePhoneBinding(config.interface_name, index, interface, clients,
                                TrustedMobileEndpoint(result.origin), result.port, option, context)
