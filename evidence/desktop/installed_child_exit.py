"""Evidence only: nonblocking observation on the original retained process handle."""
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
import os

from mobile_windows_private_acl import _bind
from evidence.desktop.installed_child_observation import ChildSample, ObservationUnavailable
from evidence.desktop.installed_first_run_evidence import _equal, _positive, _valid_binding


@dataclass(frozen=True, slots=True, repr=False)
class ChildExitSample:
    process: tuple
    exit_filetime: int
    wait_result: int
    exit_code: int


def _need(value):
    if not value:
        raise ObservationUnavailable("installed child exit unavailable")


class _Windows:
    """Only query calls and a zero-duration wait; never open/close a handle."""
    def __init__(self):
        _need(os.name == "nt" and C.sizeof(C.c_void_p) == 8)
        k = C.WinDLL("kernel32", use_last_error=True)
        pft = C.POINTER(W.FILETIME)
        self.pid = _bind(k, "GetProcessId", W.DWORD, W.HANDLE)
        self._times = _bind(k, "GetProcessTimes", W.BOOL, W.HANDLE, pft, pft, pft, pft)
        self.wait = _bind(k, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
        self._exit = _bind(k, "GetExitCodeProcess", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))

    def times(self, h):
        times = [W.FILETIME() for _ in range(4)]
        _need(self._times(h, *(C.byref(t) for t in times)))
        return tuple((t.dwHighDateTime << 32) | t.dwLowDateTime for t in times[:2])

    def code(self, h):
        out = W.DWORD()
        _need(self._exit(h, C.byref(out)))
        return out.value


def observe_pinned_exit(child_handle, *, binding, previous):
    """Borrow the same handle held continuously from launch; no lookup or retry.

    Binding and previous must come from the independent controller and its
    successful live child observation. They do not certify their own origin.
    A nonzero exit is a useful negative sample, never a clean exit verdict.
    """
    try:
        _need(_positive(child_handle) and child_handle < 2**63 and
              _valid_binding(binding) and binding.process[0] < 2**32 and
              type(previous) is ChildSample and
              _equal((previous.process, previous.exe, previous.user_sid,
                      previous.session, previous.elevation, previous.integrity_rid,
                      previous.machine),
                     (binding.process, binding.exe, binding.sid, binding.session,
                      0, 0x2000, 0x8664)) and
              type(previous.elevation_type) is int and previous.elevation_type in (1, 3))
        api = _Windows()

        def stamp():
            # Check process identity before even waiting; a wait on another
            # kind of waitable object could consume a semaphore or event.
            _need(_equal(api.pid(child_handle), binding.process[0]))
            created, exited = api.times(child_handle)
            _need(_equal(created, binding.process[1]))
            return exited

        stamp()  # Exit FILETIME may be undefined before the process signals.
        wait = api.wait(child_handle, 0)
        _need(_equal(wait, 0))  # WAIT_OBJECT_0; not WAIT_TIMEOUT/WAIT_FAILED.
        exited = stamp()
        _need(_positive(exited))
        code = api.code(child_handle)
        _need(type(code) is int and 0 <= code < 2**32)
        _need(_equal(stamp(), exited))
        return ChildExitSample(binding.process, exited, wait, code)
    except (OSError, ValueError, TypeError, AttributeError):
        raise ObservationUnavailable("installed child exit unavailable") from None
