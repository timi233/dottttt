"""Test-only post-exit evidence for the exact default IPv4 loopback listener."""
import ctypes
from ctypes import wintypes
from enum import Enum, auto
import ipaddress
import socket
import struct

from evidence.desktop import windows_target_preflight as preflight


class Result(str, Enum):
    CLEAR = "clear_and_rebindable"
    TIME_WAIT = "time_wait_and_rebindable"
    NOT_EXITED = "owned_process_not_exited_cleanly"
    LISTENER = "overlapping_listener"
    OWNED_ACTIVE = "active_row_on_exited_pid"
    OTHER_ACTIVE = "other_active_row"
    FOREIGN_TIME_WAIT = "foreign_time_wait_row"
    UNREVIEWED_ROW = "unreviewed_overlapping_row"
    TABLE_UNAVAILABLE = "tcp_snapshot_unavailable"
    BIND_UNAVAILABLE = "exclusive_bind_unavailable"
    BIND_REFUSED = "exclusive_bind_refused"


class _Rows(Enum):
    CLEAR = auto()
    TIME_WAIT = auto()


_REBINDABLE = frozenset((Result.CLEAR, Result.TIME_WAIT))
_ACTIVE = frozenset(range(3, 11))  # SYN_SENT through LAST_ACK, not TIME_WAIT.
_LOCAL = ipaddress.IPv4Address("127.0.0.1")
# MIB_TCP[6]ROW_OWNER_PID: (width, local addr, local port, state, PID).
_LAYOUT = {2: (24, 4, 8, 0, 20), 23: (56, 0, 20, 48, 52)}


def _classify(blob, family, port, exited_pid):
    width, addr_at, port_at, state_at, pid_at = _LAYOUT[family]
    if not 4 <= len(blob) <= preflight.MAX_TABLE:
        raise ValueError("TCP table size unavailable")
    count = struct.unpack_from("<I", blob)[0]
    if 4 + width * count > len(blob):
        raise ValueError("TCP table incomplete")
    reviewed_time_wait = False
    for at in range(4, 4 + width * count, width):
        if struct.unpack_from("!H", blob, at + port_at)[0] != port:
            continue
        addr_len = 4 if family == 2 else 16
        local = ipaddress.ip_address(blob[at + addr_at:at + addr_at + addr_len])
        v4 = local if family == 2 else local.ipv4_mapped
        if not (local.is_unspecified or (v4 is not None and (v4.is_unspecified or v4 == _LOCAL))):
            continue
        state = struct.unpack_from("<I", blob, at + state_at)[0]
        pid = struct.unpack_from("<I", blob, at + pid_at)[0]
        if state == 2:  # LISTEN, regardless of recorded owner.
            return Result.LISTENER
        if state in _ACTIVE:
            return Result.OWNED_ACTIVE if pid == exited_pid else Result.OTHER_ACTIVE
        # The sole tolerated non-listening row has the known termination state
        # TIME_WAIT on the actual IPv4 endpoint. Never treat wildcard,
        # mapped IPv6, DELETE_TCB, CLOSED or future state values as that flow.
        if state != 11 or family != 2 or v4 != _LOCAL:
            return Result.UNREVIEWED_ROW
        if pid not in (0, exited_pid):
            return Result.FOREIGN_TIME_WAIT
        remote = ipaddress.IPv4Address(blob[at + 12:at + 16])
        remote_port = struct.unpack_from("!H", blob, at + 16)[0]
        if remote != _LOCAL or not remote_port or remote_port == port:
            return Result.UNREVIEWED_ROW
        # A zero PID is not ownership proof. The known state and exact
        # loopback tuple are merely an input to the independent Winsock check.
        reviewed_time_wait = True
    return _Rows.TIME_WAIT if reviewed_time_wait else _Rows.CLEAR


def _tables():
    # Same native table kind and bounded allocation as the existing install
    # preflight, but no change to that preflight's stricter collision rule.
    read = preflight._api("iphlpapi", "GetExtendedTcpTable", wintypes.DWORD, ctypes.c_void_p,
                         ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                         ctypes.c_int, wintypes.ULONG)
    for family in _LAYOUT:
        needed = wintypes.DWORD()
        status = read(None, ctypes.byref(needed), False, family, 5, 0)  # OWNER_PID_ALL.
        for _ in range(3):
            if status != 122 or not 4 <= needed.value <= preflight.MAX_TABLE:
                raise OSError("TCP snapshot unavailable")
            capacity = needed.value
            block = ctypes.create_string_buffer(capacity)
            status = read(block, ctypes.byref(needed), False, family, 5, 0)
            if status == 0:
                if not 4 <= needed.value <= capacity:
                    raise OSError("TCP snapshot size unavailable")
                yield family, block.raw[:needed.value]
                break
        else:
            raise OSError("TCP snapshot did not stabilize")


def _exclusive_bind(port):
    # This is a single real bind, using the same family, address and
    # SO_EXCLUSIVEADDRUSE as the product. Never connect, listen, reuse or wait.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind((str(_LOCAL), port))
            except OSError:
                return Result.BIND_REFUSED
    except (AttributeError, OSError):
        return Result.BIND_UNAVAILABLE
    return None


def after_exit(process, port):
    # Only callers retaining the exact Popen from this acceptance lane use
    # this check. Never identify a departed process from an untrusted PID.
    if type(process.pid) is not int or process.pid <= 0 or process.poll() != 0:
        return Result.NOT_EXITED
    try:
        seen, has_time_wait = set(), False
        for family, table in _tables():
            if family not in _LAYOUT or family in seen:
                return Result.TABLE_UNAVAILABLE
            seen.add(family)
            result = _classify(table, family, port, process.pid)
            if type(result) is Result:
                return result
            has_time_wait |= result is _Rows.TIME_WAIT
        if seen != _LAYOUT.keys():
            return Result.TABLE_UNAVAILABLE
    except (AttributeError, OSError, ValueError):
        return Result.TABLE_UNAVAILABLE
    bound = _exclusive_bind(port)
    if bound is not None:
        return bound
    return Result.TIME_WAIT if has_time_wait else Result.CLEAR
