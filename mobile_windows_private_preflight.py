"""Read-only Windows private-phone interface and endpoint preflight.

Native source: Microsoft IP Helper GetUnicastIpAddressTable (AF_INET),
GetIfEntry2Ex (state without statistics), and FreeMibTable. The evidence is a
point-in-time, caller-context inventory, not an inbound TCP interface pin.
Winsock IP_UNICAST_IF affects transmission, IP_IFLIST/IP_RECVIF apply to
datagrams, and configurable strong-host policy is not socket-level proof.
Certificate/key/CA checks remain a separate offline gate. This module does
not open TLS file paths (including UNC or reparse paths), start listeners,
send packets, resolve DNS, or change interfaces, firewall, trust or routes.
"""
from ctypes import (
    POINTER, Structure, Union, byref, c_int32, c_int64, c_uint8, c_uint16, c_uint32,
    c_uint64, c_void_p, sizeof,
)
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import sys
from uuid import UUID

from mobile_private_phone_preflight import (
    PrivatePhonePreflightError, _check_interface, _check_origin, _private_address,
)


_AF_INET = 2
_MAX_ADDRESS_ROWS = 4096
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
_IF_STATE_WITHOUT_STATS = 2  # MibIfEntryNormalWithoutStatistics
_FLAGS_HARDWARE = 0x01
_FLAGS_CONNECTOR = 0x04
_ALLOWED_LINK_FLAGS = _FLAGS_HARDWARE | _FLAGS_CONNECTOR


class _SockAddrV4(Structure):
    _fields_ = [("family", c_uint16), ("port", c_uint16), ("address", c_uint8 * 4), ("padding", c_uint8 * 8)]


class _SockAddrV6(Structure):
    _fields_ = [("family", c_uint16), ("port", c_uint16), ("flow", c_uint32), ("address", c_uint8 * 16), ("scope", c_uint32)]


class _SockAddrInet(Union):
    _fields_ = [("v4", _SockAddrV4), ("v6", _SockAddrV6), ("family", c_uint16)]


class _Guid(Structure):
    _fields_ = [("part1", c_uint32), ("part2", c_uint16), ("part3", c_uint16), ("part4", c_uint8 * 8)]


class _UnicastRow(Structure):
    _fields_ = [("address", _SockAddrInet), ("luid", c_uint64), ("index", c_uint32),
                ("prefix_origin", c_int32), ("suffix_origin", c_int32),
                ("valid_for", c_uint32), ("preferred_for", c_uint32), ("prefix_length", c_uint8),
                ("skip_as_source", c_uint8), ("dad_state", c_int32), ("scope", c_uint32), ("created", c_int64)]


class _UnicastTable(Structure):
    # The documented table has alignment padding before its first element.
    _fields_ = [("count", c_uint32), ("first", _UnicastRow)]


class _InterfaceRow(Structure):
    # Win64 LLP64: Windows ULONG is 32 bits and WCHAR is 16 bits, including
    # when this layout is inspected in a synthetic Unix test environment.
    _fields_ = [("luid", c_uint64), ("index", c_uint32), ("guid", _Guid),
                ("alias", c_uint16 * 257), ("description", c_uint16 * 257),
                ("physical_address_length", c_uint32), ("physical_address", c_uint8 * 32),
                ("permanent_address", c_uint8 * 32), ("mtu", c_uint32), ("if_type", c_uint32),
                ("tunnel_type", c_int32), ("medium", c_int32), ("physical_medium", c_int32),
                ("access_type", c_int32), ("direction", c_int32), ("flags", c_uint8),
                ("oper_status", c_int32), ("admin_status", c_int32), ("media_state", c_int32),
                ("network_guid", _Guid), ("connection_type", c_int32),
                ("link_speed_and_statistics_tail", c_uint64 * 20)]


def _layout_supported():
    return (sys.byteorder == "little" and sizeof(c_void_p) == 8 and sizeof(_SockAddrInet) == 28
            and sizeof(_UnicastRow) == 80 and _UnicastRow.luid.offset == 32
            and _UnicastRow.prefix_length.offset == 60 and _UnicastRow.created.offset == 72
            and _UnicastTable.first.offset == 8 and sizeof(_InterfaceRow) == 1352
            and _InterfaceRow.guid.offset == 12 and _InterfaceRow.flags.offset == 1152
            and _InterfaceRow.link_speed_and_statistics_tail.offset == 1192)


@dataclass(frozen=True, repr=False)
class _AssignedAddress:
    luid: int
    index: int
    prefix: int
    created: int
    valid: bool


@dataclass(frozen=True, repr=False)
class _AdapterState:
    luid: int
    index: int
    guid: str
    network_guid: bytes
    link_kind: str | None


@dataclass(frozen=True, repr=False)
class WindowsPrivateInterfaceEvidence:
    adapter_guid: str
    interface_cidr: str
    # Windows can reassign this integer after disable/enable. Use the GUID
    # for explicit owner selection and re-read the adapter before later use.
    observed_interface_index: int
    link_kind: str


@dataclass(frozen=True, repr=False)
class WindowsPrivatePhonePreflight:
    interface: WindowsPrivateInterfaceEvidence
    client_cidr: str
    origin: str
    tls_hostname: str
    port: int

    @property
    def tls_identity_verified(self):
        return False

    @property
    def inbound_interface_pin_verified(self):
        return False

    @property
    def private_listener_allowed(self):
        return False


def _link_kind(row):
    if (row.flags & _FLAGS_HARDWARE == 0 or row.flags & ~_ALLOWED_LINK_FLAGS
            or (row.oper_status, row.admin_status, row.media_state) != (1, 1, 1)
            or (row.tunnel_type, row.access_type, row.direction, row.connection_type) != (0, 2, 0, 1)
            or row.physical_address_length != 6):
        return None
    # Positive OS-reported LAN media evidence. Do not use descriptions or
    # names like "Ethernet" to infer that a VPN, vSwitch, or bridge is physical.
    if row.if_type == 6 and row.medium == 0 and row.physical_medium == 14 and row.flags & _FLAGS_CONNECTOR:
        return "ethernet"
    if row.if_type == 71 and row.medium in (0, 16) and row.physical_medium in (1, 9):
        return "wifi"
    return None


def _system_ip_helper():
    if sys.platform != "win32" or not _layout_supported():
        raise PrivatePhonePreflightError("supported_win64_ip_helper_required")
    from ctypes import WinDLL

    return WinDLL("iphlpapi.dll", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)


class _WindowsIpHelper:
    def __init__(self):
        try:
            self._library = _system_ip_helper()
            self._table = self._library.GetUnicastIpAddressTable
            self._table.argtypes = (c_uint16, POINTER(c_void_p))
            self._table.restype = c_uint32
            self._free = self._library.FreeMibTable
            self._free.argtypes = (c_void_p,)
            self._free.restype = None
            self._interface = self._library.GetIfEntry2Ex
            self._interface.argtypes = (c_int32, POINTER(_InterfaceRow))
            self._interface.restype = c_uint32
        except (OSError, AttributeError, ImportError):
            raise PrivatePhonePreflightError("windows_ip_helper_unavailable") from None

    def matching_addresses(self, wanted):
        table = c_void_p()
        if self._table(_AF_INET, byref(table)) != 0 or table.value is None:
            raise PrivatePhonePreflightError("windows_unicast_inventory_unavailable")
        try:
            count = c_uint32.from_address(table.value).value
            if count > _MAX_ADDRESS_ROWS:
                raise PrivatePhonePreflightError("windows_unicast_inventory_unbounded")
            rows = []
            start = table.value + _UnicastTable.first.offset
            for index in range(count):
                row = _UnicastRow.from_address(start + index * sizeof(_UnicastRow))
                if row.address.family != _AF_INET:
                    raise PrivatePhonePreflightError("windows_unicast_inventory_family_unexpected")
                if IPv4Address(bytes(row.address.v4.address)) == wanted:
                    # IpDadStatePreferred; manual or DHCP configuration only,
                    # never a SkipAsSource/cluster-style address alias.
                    live = (row.dad_state == 4 and row.prefix_origin in (1, 3) and row.suffix_origin in (1, 3)
                            and row.skip_as_source == 0 and 0 < row.preferred_for <= row.valid_for
                            and row.created > 0 and row.address.v4.port == 0)
                    rows.append(_AssignedAddress(row.luid, row.index, row.prefix_length, row.created, live))
            return tuple(rows)
        finally:
            self._free(table)

    def adapter_state(self, luid):
        row = _InterfaceRow()
        row.luid = luid
        if self._interface(_IF_STATE_WITHOUT_STATS, byref(row)) != 0:
            raise PrivatePhonePreflightError("windows_adapter_state_unavailable")
        # No aliases, MACs, metrics, gateways, or DNS records leave the ABI.
        return _AdapterState(row.luid, row.index, str(UUID(bytes_le=bytes(row.guid))),
                             bytes(row.network_guid), _link_kind(row))


def _selection(adapter_guid, interface_cidr):
    try:
        if (type(adapter_guid) is not str or len(adapter_guid) != 36 or type(interface_cidr) is not str
                or len(interface_cidr) > 18):
            raise ValueError
        guid = UUID(adapter_guid)
        interface = IPv4Interface(interface_cidr)
        if guid.int == 0 or str(guid) != adapter_guid or str(interface) != interface_cidr:
            raise ValueError
    except ValueError:
        raise PrivatePhonePreflightError("exact_windows_adapter_guid_and_ipv4_prefix_required") from None
    _check_interface(_private_address(str(interface.ip)), (str(interface),))
    return interface


def _matching_assignment(api, interface):
    rows = api.matching_addresses(interface.ip)
    if len(rows) != 1:
        raise PrivatePhonePreflightError("windows_ipv4_assignment_missing_or_ambiguous")
    row, = rows
    if not row.valid or row.prefix != interface.network.prefixlen or row.luid == 0 or row.index == 0:
        raise PrivatePhonePreflightError("windows_exact_ipv4_assignment_not_ready")
    return row


def _proof(api, guid, interface):
    assignment = _matching_assignment(api, interface)
    state = api.adapter_state(assignment.luid)
    if (state.luid, state.index, state.guid) != (assignment.luid, assignment.index, guid):
        raise PrivatePhonePreflightError("windows_assigned_adapter_identity_mismatch")
    if state.link_kind is None:
        raise PrivatePhonePreflightError("windows_physical_lan_adapter_not_verified")
    if _matching_assignment(api, interface) != assignment or api.adapter_state(assignment.luid) != state:
        raise PrivatePhonePreflightError("windows_private_interface_changed_during_check")
    return assignment, state


def _evidence(guid, interface, proof):
    return WindowsPrivateInterfaceEvidence(guid, str(interface), proof[0].index, proof[1].link_kind)


def inspect_windows_private_interface(*, enabled=False, adapter_guid=None, interface_cidr=None):
    """Inspect one already configured, explicitly selected address; no network I/O."""
    if enabled is not True:
        return None
    interface = _selection(adapter_guid, interface_cidr)
    return _evidence(adapter_guid, interface, _proof(_WindowsIpHelper(), adapter_guid, interface))


def preflight_windows_private_phone_transport(*, enabled=False, adapter_guid=None, interface_cidr=None,
                                              client_cidr=None, origin=None, trusted_name_binding=None):
    """Verify the proposed authority and the live assignment, not its TLS or ingress."""
    if enabled is not True:
        return None
    interface = _selection(adapter_guid, interface_cidr)
    try:
        if type(client_cidr) is not str or len(client_cidr) > 18:
            raise ValueError
        clients = IPv4Network(client_cidr, strict=True)
        excluded = {interface.ip, interface.network.network_address, interface.network.broadcast_address}
        if (str(clients) != client_cidr or clients.prefixlen < 24 or not clients.subnet_of(interface.network)
                or clients.num_addresses <= sum(addr in clients for addr in excluded)):
            raise ValueError
    except ValueError:
        raise PrivatePhonePreflightError("bounded_windows_private_clients_required") from None
    tls_name, port = _check_origin(origin, interface.ip, trusted_name_binding)
    facts = _proof(_WindowsIpHelper(), adapter_guid, interface)
    return WindowsPrivatePhonePreflight(_evidence(adapter_guid, interface, facts), str(clients), origin, tls_name, port)
