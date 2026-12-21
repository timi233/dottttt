"""Read-only Windows source-test context for a strict Tk hit-test failure."""
import ctypes as C
from ctypes import wintypes as W
import os
import sys


class _MonitorInfo(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]


def _rect(rect):
    return rect.left, rect.top, rect.right, rect.bottom


class _User32:
    def __init__(self):
        library = C.WinDLL("user32", use_last_error=True)

        def fn(name, returns, *args):
            f = getattr(library, name)
            f.restype, f.argtypes = returns, args
            return f

        self._pid = fn("GetWindowThreadProcessId", W.DWORD, W.HWND, W.LPDWORD)
        self._ga = fn("GetAncestor", W.HWND, W.HWND, W.UINT)
        self._frame = fn("GetWindowRect", W.BOOL, W.HWND, W.LPRECT)
        self._client = fn("GetClientRect", W.BOOL, W.HWND, W.LPRECT)
        self._to_screen = fn("ClientToScreen", W.BOOL, W.HWND, W.LPPOINT)
        self._metric = fn("GetSystemMetrics", C.c_int, C.c_int)
        self._monitor = fn("MonitorFromWindow", W.HMONITOR, W.HWND, W.DWORD)
        self._info = fn("GetMonitorInfoW", W.BOOL, W.HMONITOR, C.POINTER(_MonitorInfo))
        self._hit = fn("WindowFromPoint", W.HWND, W.POINT)

    def owns(self, hwnd):
        pid = W.DWORD()
        return bool(self._pid(hwnd, C.byref(pid))) and pid.value == os.getpid()

    def top(self, hwnd):
        return self._ga(hwnd, 2)  # GA_ROOT

    def frame(self, top):
        rect = W.RECT()
        if not self._frame(top, C.byref(rect)):
            raise OSError("outer frame unavailable")
        return _rect(rect)

    def client_basis(self, hwnd):
        rect, origin = W.RECT(), W.POINT()
        if not self._client(hwnd, C.byref(rect)) or not self._to_screen(hwnd, C.byref(origin)):
            raise OSError("client basis unavailable")
        return (origin.x, origin.y), (rect.right - rect.left, rect.bottom - rect.top)

    def virtual_screen(self):
        x, y, w, h = (self._metric(index) for index in (76, 77, 78, 79))
        return x, y, x + w, y + h

    def monitor(self, top):
        handle = self._monitor(top, 0)  # MONITOR_DEFAULTTONULL: no inferred monitor.
        info = _MonitorInfo()
        info.cbSize = C.sizeof(info)
        if not handle or not self._info(handle, C.byref(info)):
            return None, None
        return _rect(info.rcMonitor), _rect(info.rcWork)

    def hit(self, point):
        return self._hit(W.POINT(*point))


def _contains(rect, point):
    if rect is None:
        return "unavailable"
    left, top, right, bottom = rect
    if not left < right or not top < bottom:
        return "unavailable"
    x, y = point
    return "inside" if left <= x < right and top <= y < bottom else "outside"


def _classify(api, hwnd, tk_basis, point):
    if not api.owns(hwnd):
        return "windows_hit=unavailable"
    top = api.top(hwnd)
    if not top or not api.owns(top):
        return "windows_hit=unavailable"
    origin, size = api.client_basis(hwnd)
    if (origin, size) != tk_basis or min(size) <= 0:
        # Prevent a misleading comparison across DPI/virtual-coordinate bases.
        return "windows_tk_basis=mismatch"
    monitor, work_area = api.monitor(top)
    x, y = origin
    w, h = size
    screen, client = _contains(api.virtual_screen(), point), _contains((x, y, x + w, y + h), point)
    handle = api.hit(point)
    if handle:
        hit_top = api.top(handle)
        owner = ("owned" if hit_top == top else "other") if hit_top else "unavailable"
    else:
        owner = "none"
    return (f"windows_tk_basis=matched, virtual_screen={screen}, tk_client={client}, "
            f"root_monitor={_contains(monitor, point)}, work_area={_contains(work_area, point)}, "
            f"native_top_hit={owner}")


def describe_windows_tk_hit(root, screen_x, screen_y):
    """Only enum observations. Do not let optional diagnostics relax a test."""
    if sys.platform != "win32":
        return "windows_hit=not_applicable"
    point = (screen_x, screen_y)
    if any(type(value) is not int or not -(2**31) <= value < 2**31 for value in point):
        return "windows_hit=unavailable"
    try:
        basis = ((root.winfo_rootx(), root.winfo_rooty()), (root.winfo_width(), root.winfo_height()))
        return _classify(_User32(), root.winfo_id(), basis, point)
    except Exception:
        # This is only context for the original failure: never replace it
        # with a platform error or leak a window, monitor or OS identity.
        return "windows_hit=unavailable"
