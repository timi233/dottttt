"""Read-only, fail-closed target screening; no install, profile access or authorization.

Call with python -B -m evidence.desktop.windows_standard_target_gate. Output is
one fixed status. The current process token is not an account inventory or an
observation of the installer. The result never proves disposable ownership.
"""
import ctypes as C
from ctypes import wintypes as W
import os
import sys
from contextlib import contextmanager

from evidence.desktop.windows_target_preflight import _api


MATCH = "candidate_process_context_only"
TARGET = "ineligible_target"
TOKEN = "ineligible_token"
UNKNOWN = "observation_unavailable"
# Explicit reviewed Windows 11 release trains. Reject unrecognized future ones.
BUILDS = frozenset((22000, 22621, 22631, 26100, 26200, 26300, 28000))


class _Missing(ValueError):
    pass


def _need(ok):
    if not ok:
        raise _Missing()


def _sid(data, base, pointer, lower):
    # Decode from the returned bytes; never dereference the OS-supplied pointer.
    off = pointer - base
    _need(lower <= off <= len(data) - 8 and off % 4 == 0)
    revision, count = data[off:off + 2]
    _need(revision == 1 and 0 < count <= 15 and off + 8 + 4 * count <= len(data))
    return data[off:off + 8 + 4 * count]


def _well_known(authority, *sub):
    return bytes((1, len(sub))) + authority.to_bytes(6, "big") + b"".join(
        value.to_bytes(4, "little") for value in sub)


_LOCAL, _INTERACTIVE = _well_known(5, 113), _well_known(5, 4)
_ADMINS, _LOCAL_ADMIN = _well_known(5, 32, 544), _well_known(5, 114)
_MEDIUM = _well_known(16, 8192)


def _groups_match(data, base):
    # TOKEN_GROUPS for the required native x64 process: DWORD, alignment
    # padding, then 16 bytes per SID_AND_ATTRIBUTES. Ignore unrelated SIDs.
    _need(len(data) >= 8)
    count = int.from_bytes(data[:4], "little")
    end = 8 + 16 * count
    _need(0 < count and end <= len(data))
    found = {}
    for off in range(8, end, 16):
        k = _sid(data, base, int.from_bytes(data[off:off + 8], "little"), end)
        if k in (_LOCAL, _INTERACTIVE, _ADMINS, _LOCAL_ADMIN):
            _need(k not in found)
            found[k] = int.from_bytes(data[off + 8:off + 12], "little")
    # Do not use CheckTokenMembership: disabled/deny-only admin is disqualifying.
    return (_ADMINS not in found and _LOCAL_ADMIN not in found
            and all((found.get(k, 0) & 0x14) == 0x04 for k in (_LOCAL, _INTERACTIVE)))


def _token_match(read, session):
    def word(kind):
        data, _ = read(kind)
        _need(len(data) == 4)
        return int.from_bytes(data, "little")

    # Primary, exact process session, no linked/elevated/restricted/UIAccess/
    # AppContainer token. Do not open any linked token or inspect its owner.
    if any(word(kind) != value for kind, value in (
            (8, 1), (12, session), (18, 1), (20, 0), (21, 0), (26, 0), (29, 0))):
        return False
    data, base = read(25)  # TokenIntegrityLevel
    _need(len(data) >= 16)
    if _sid(data, base, int.from_bytes(data[:8], "little"), 16) != _MEDIUM:
        return False
    return _groups_match(*read(2))  # TokenGroups


def _screen(api):
    product, version, width = api.platform()
    if (product != 1 or version[:2] != (10, 0) or version[2] not in BUILDS
            or width != 8 or api.machines() != (0, 0x8664)):
        return TARGET
    session = api.session()
    if not 0 < session < 0xffffffff or not api.no_thread_token():
        return TOKEN
    with api.process_token_reader() as read:
        verdict = MATCH if _token_match(read, session) else TOKEN
    return verdict if api.no_thread_token() else TOKEN


class _Windows:
    @staticmethod
    def platform():
        # Read version and workstation/server type from the same native snapshot.
        class Version(C.Structure):
            _fields_ = [("size", W.DWORD), ("major", W.DWORD), ("minor", W.DWORD),
                        ("build", W.DWORD), ("platform_id", W.DWORD),
                        ("service_pack", W.WCHAR * 128), ("sp_major", W.WORD),
                        ("sp_minor", W.WORD), ("suite", W.WORD), ("product", W.BYTE),
                        ("reserved", W.BYTE)]
        v = Version()
        v.size = C.sizeof(v)
        _need(v.size == 284 and _api("ntdll", "RtlGetVersion", C.c_long, C.POINTER(Version))(C.byref(v)) == 0)
        return v.product, (v.major, v.minor, v.build), C.sizeof(C.c_void_p)

    @staticmethod
    def _self():
        return _api("kernel32", "GetCurrentProcess", W.HANDLE)()

    def machines(self):
        guest, native = W.USHORT(), W.USHORT()
        fn = _api("kernel32", "IsWow64Process2", W.BOOL, W.HANDLE,
                  C.POINTER(W.USHORT), C.POINTER(W.USHORT))
        _need(fn(self._self(), C.byref(guest), C.byref(native)))
        return guest.value, native.value

    @staticmethod
    def session():
        v = W.DWORD()
        fn = _api("kernel32", "ProcessIdToSessionId", W.BOOL, W.DWORD, C.POINTER(W.DWORD))
        _need(fn(os.getpid(), C.byref(v)))
        return v.value

    @staticmethod
    def _close(handle):
        _need(_api("kernel32", "CloseHandle", W.BOOL, W.HANDLE)(handle))

    def no_thread_token(self):
        thread = _api("kernel32", "GetCurrentThread", W.HANDLE)()
        token = W.HANDLE()
        fn = _api("advapi32", "OpenThreadToken", W.BOOL, W.HANDLE, W.DWORD, W.BOOL, C.POINTER(W.HANDLE))
        C.set_last_error(0)
        if fn(thread, 8, True, C.byref(token)):  # TOKEN_QUERY only
            self._close(token)
            return False
        _need(C.get_last_error() == 1008)  # ERROR_NO_TOKEN; denied != absent
        return True

    @contextmanager
    def _own_query_token(self):
        # Shared only with the dormant profile-evidence sampler. The caller
        # borrows this exact TOKEN_QUERY handle during this scope.
        token = W.HANDLE()
        open_token = _api("advapi32", "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
        query = _api("advapi32", "GetTokenInformation", W.BOOL, W.HANDLE, C.c_int,
                     C.c_void_p, W.DWORD, C.POINTER(W.DWORD))
        _need(open_token(self._self(), 8, C.byref(token)) and token.value)
        try:
            def read(kind):
                n = W.DWORD()
                C.set_last_error(0)
                _need(not query(token, kind, None, 0, C.byref(n)) and C.get_last_error() == 122
                      and 1 <= n.value <= 65536)
                buf = C.create_string_buffer(n.value)
                _need(query(token, kind, buf, len(buf), C.byref(n)) and 0 < n.value <= len(buf))
                return buf.raw[:n.value], C.addressof(buf)
            yield token, read
        finally:
            self._close(token)

    @contextmanager
    def process_token_reader(self):
        with self._own_query_token() as (_, read):
            yield read


def observe():
    if os.name != "nt":
        return TARGET
    try:
        return _screen(_Windows())
    except (ValueError, OSError, TypeError, IndexError, AttributeError):
        return UNKNOWN


def main(argv):
    result = UNKNOWN if argv else observe()
    print(result)
    return 0 if result == MATCH else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
