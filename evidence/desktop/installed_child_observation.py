"""Dormant read-only observation of an already-owned, pinned installation child.

No PID lookup, launch, CLI, event synthesis or first-run verdict. The trusted
test controller must pin the verified artifact and its path from before launch
through return, and retain its original process handle. A later path lookup
or a caller's assertion alone cannot establish mapped-image provenance.
"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import os
import re

from mobile_windows_app_preflight import _AppNative, _reviewed_path
from mobile_windows_private_acl import _bind, _local_shape
from evidence.desktop.installed_first_run_evidence import _file_id, _positive
from evidence.desktop import windows_standard_target_gate as standard


class ObservationUnavailable(ValueError):
    pass


def _need(condition):
    if not condition:
        raise ObservationUnavailable("installed child observation unavailable")


@dataclass(frozen=True, slots=True, repr=False)
class ChildSample:
    process: tuple
    exe: tuple
    user_sid: str
    session: int
    elevation: int
    elevation_type: int
    integrity_rid: int
    machine: int


def _bounded_sid(blob, address, pointer_width):
    # TOKEN_USER and TOKEN_MANDATORY_LABEL both begin with SID_AND_ATTRIBUTES.
    # Never dereference a returned pointer. Decode only within returned bytes.
    _need(pointer_width in (4, 8) and len(blob) >= 2 * pointer_width)
    ptr = int.from_bytes(blob[:pointer_width], "little")
    start = ptr - address
    _need(2 * pointer_width <= start <= len(blob) - 8 and start % 4 == 0)
    rev, count = blob[start:start+2]
    _need(rev == 1 and 1 <= count <= 15 and start + 8 + 4 * count <= len(blob))
    authority = int.from_bytes(blob[start+2:start+8], "big")
    subs = tuple(int.from_bytes(blob[i:i+4], "little")
                 for i in range(start+8, start+8+count*4, 4))
    return authority, subs


class _Windows(_AppNative):
    def __init__(self):
        _need(os.name == "nt" and C.sizeof(C.c_void_p) == 8)
        super().__init__()
        k = C.WinDLL("kernel32", use_last_error=True)
        pft = C.POINTER(W.FILETIME)
        self._pid = _bind(k, "GetProcessId", W.DWORD, W.HANDLE)
        self._times = _bind(k, "GetProcessTimes", W.BOOL, W.HANDLE, pft, pft, pft, pft)
        self._wait = _bind(k, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
        self._image = _bind(k, "QueryFullProcessImageNameW", W.BOOL, W.HANDLE,
                            W.DWORD, W.LPWSTR, C.POINTER(W.DWORD))
        self._machine = _bind(k, "IsWow64Process2", W.BOOL, W.HANDLE,
                              C.POINTER(W.USHORT), C.POINTER(W.USHORT))

    def stamp(self, child):
        _need(self._wait(child, 0) == 258)  # WAIT_TIMEOUT: same handle still live.
        pid = self._pid(child)
        times = [W.FILETIME() for _ in range(4)]
        _need(pid and self._times(child, *(C.byref(t) for t in times)))
        return pid, (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def image(self, child):
        buf = C.create_unicode_buffer(512)
        n = W.DWORD(len(buf))
        _need(self._image(child, 0, buf, C.byref(n)) and 0 < n.value < len(buf))
        return buf[:n.value]

    def machines(self, child):
        guest, native = W.USHORT(), W.USHORT()
        _need(self._machine(child, C.byref(guest), C.byref(native)))
        return guest.value, native.value

    @contextmanager
    def query_token(self, child):
        value = W.HANDLE()
        _need(self._token(child, 8, C.byref(value)))  # TOKEN_QUERY only.
        try:
            _need(value.value)
            yield value
        finally:
            _need(self.close(value))  # Checked before publishing any result.

    def raw(self, token, kind):
        n = W.DWORD()
        C.set_last_error(0)
        _need(not self._token_info(token, kind, None, 0, C.byref(n)) and
              C.get_last_error() == 122 and 1 <= n.value <= 4096)
        buf = C.create_string_buffer(n.value)
        _need(self._token_info(token, kind, buf, len(buf), C.byref(n)) and
              0 < n.value <= len(buf))
        return buf.raw[:n.value], C.addressof(buf)


def _token_fields(api, child, *, standard_context=False):
    with api.query_token(child) as token:
        def dword(kind):
            b, _ = api.raw(token, kind)
            _need(len(b) == 4)
            return int.from_bytes(b, "little")

        def sid(kind):
            b, addr = api.raw(token, kind)
            return _bounded_sid(b, addr, C.sizeof(C.c_void_p))

        session, elevation, elevation_type = dword(12), dword(20), dword(18)
        _need(session > 0 and elevation == 0 and elevation_type in (1, 3))
        _need(sid(25) == (16, (8192,)))  # S-1-16-8192, not just a matching last RID.
        if standard_context:
            # Inspect this exact primary process token, not the controller token.
            # Neither non-elevation nor a previous generic ChildSample suffices.
            _need(session < 0xffffffff and elevation_type == 1 and
                  standard._token_match(lambda kind: api.raw(token, kind), session))
        authority, subs = sid(1)
        _need(authority == 5)
        user = "S-1-5-" + "-".join(map(str, subs))
        return user, session, elevation, elevation_type, 8192


def _sample(api, child, image_pin, pid, creation, name, file_id, user_sid, session, *, standard_context=False):
    _need(_positive(child) and _positive(image_pin) and child != image_pin and
          max(child, image_pin) < 2**63 and type(name) is str and
          type(user_sid) is str and re.fullmatch(r"S-1-5(?:-[0-9]{1,10}){1,15}", user_sid) and
          type(session) is int and 0 < session < 2**32 and
          _positive(pid) and pid < 2**32 and _positive(creation) and _file_id(file_id))
    drive, parts = _local_shape(name)
    _need(parts[-3:] == ["Programs", "Dottttt", "Dottttt.exe"] and api.fixed_ntfs(drive))

    def bound():
        stamp = api.stamp(child)
        _need(stamp == (pid, creation) and api.image(child) == name)
        _reviewed_path(api, image_pin, name, directory=False)
        identity = api.identity(image_pin)
        _need(identity == file_id and api.machines(child) == (0, 0x8664))
        return stamp, identity

    stamp, identity = bound()
    observed = _token_fields(api, child, standard_context=standard_context)
    _need(observed[:2] == (user_sid, session))
    _need(_token_fields(api, child, standard_context=standard_context) == observed)  # Two query handles.
    _need(bound() == (stamp, identity))
    return ChildSample(stamp, identity, *observed, 0x8664)


def observe_pinned_child(child_handle, image_handle, *, pid, creation_filetime, image_path, image_file_id,
                         user_sid, session_id):
    """Caller retains both handles. Returns one sample, never a custody grant."""
    try:
        return _sample(_Windows(), child_handle, image_handle, pid, creation_filetime,
                       image_path, image_file_id, user_sid, session_id)
    except (OSError, ValueError, TypeError, AttributeError):
        raise ObservationUnavailable("installed child observation unavailable") from None


@dataclass(frozen=True, slots=True, repr=False)
class StandardChildContext:
    """A bounded primary-token/host sample; not an account or custody verdict."""
    child: ChildSample
    workstation_build: int


def observe_pinned_standard_child(child_handle, image_handle, *, pid, creation_filetime, image_path,
                                  image_file_id, user_sid, session_id):
    """QA-only stronger sample. No launch, PID lookup, token mutation or grant.

    Requires the same prelaunch image pin and retained child handle as
    observe_pinned_child. The independent controller must separately screen
    its own process and know the account/desktop provenance.
    """
    try:
        api = _Windows()
        host = standard._Windows.platform()
        product, version, width = host
        _need(product == 1 and width == 8 and len(version) == 3 and
              version[:2] == (10, 0) and version[2] in standard.BUILDS)
        child = _sample(api, child_handle, image_handle, pid, creation_filetime,
                        image_path, image_file_id, user_sid, session_id, standard_context=True)
        _need(standard._Windows.platform() == host)
        return StandardChildContext(child, version[2])
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        raise ObservationUnavailable("installed child standard context unavailable") from None
