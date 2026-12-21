"""Fit the ordinary Tk window once to its own Win32 monitor's work area.

All rectangles use half-open desktop coordinates, not Tk geometry-string
offsets (a '-' there means distance from the opposite edge of the screen).
Never set process DPI awareness or install an ongoing move/resize handler.
"""
from ctypes import wintypes as W
import ctypes as C
import os
import tkinter as tk


def _inside(inner, outer):
    l, t, r, b = inner
    x, y, xx, yy = outer
    return x <= l < r <= xx and y <= t < b <= yy


def _fit_frame(frame, client, monitor, work, minimum):
    """Return a new outer rectangle, or None when unchanged/incoherent."""
    if not _inside(client, frame) or not _inside(work, monitor):
        return None
    l, t, r, b = frame
    x, y, xx, yy = client
    mw, mh = minimum
    if mw <= 0 or mh <= 0 or xx - x < mw or yy - y < mh:
        return None  # transient/unmapped/inconsistent geometry
    wl, wt, wr, wb = work
    # Keep the current size if translation suffices. On a genuinely tiny
    # monitor keep the supported minimum and put the title bar within reach.
    fw = min(r - l, max(wr - wl, mw + (r - l) - (xx - x)))
    fh = min(b - t, max(wb - wt, mh + (b - t) - (yy - y)))
    left, top = max(wl, min(l, wr - fw)), max(wt, min(t, wb - fh))
    fitted = (left, top, left + fw, top + fh)
    return None if fitted == frame else fitted


class _MonitorInfo(C.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]


def _rect(rect):
    return (rect.left, rect.top, rect.right, rect.bottom)


class _User32:
    def __init__(self):
        lib = C.WinDLL("user32", use_last_error=True)
        def fn(name, result, *args):
            call = getattr(lib, name)
            call.restype, call.argtypes = result, args
            return call
        self.ancestor = fn("GetAncestor", W.HWND, W.HWND, W.UINT)
        self.pid = fn("GetWindowThreadProcessId", W.DWORD, W.HWND, W.LPDWORD)
        self.visible = fn("IsWindowVisible", W.BOOL, W.HWND)
        self.iconic = fn("IsIconic", W.BOOL, W.HWND)
        self.zoomed = fn("IsZoomed", W.BOOL, W.HWND)
        self.client = fn("GetClientRect", W.BOOL, W.HWND, W.LPRECT)
        self.to_screen = fn("ClientToScreen", W.BOOL, W.HWND, W.LPPOINT)
        self.frame = fn("GetWindowRect", W.BOOL, W.HWND, W.LPRECT)
        self.monitor = fn("MonitorFromWindow", W.HMONITOR, W.HWND, W.DWORD)
        self.info = fn("GetMonitorInfoW", W.BOOL, W.HMONITOR, C.POINTER(_MonitorInfo))
        self.position = fn("SetWindowPos", W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int,
                           C.c_int, C.c_int, W.UINT)

    def owns(self, hwnd):
        pid = W.DWORD()
        return bool(hwnd and self.pid(hwnd, C.byref(pid)) and pid.value == os.getpid())


def _fit_native(root, api):
    if (not root.winfo_ismapped() or root.state() != "normal" or root.overrideredirect()
            or root.attributes("-fullscreen")):
        return False
    hwnd = root.winfo_id()
    if not api.owns(hwnd):
        return False
    top = api.ancestor(hwnd, 2)  # GA_ROOT (never the owner of a popup)
    if not api.owns(top) or not api.visible(top) or api.iconic(top) or api.zoomed(top):
        return False
    client, frame = W.RECT(), W.RECT()
    if not api.client(hwnd, C.byref(client)) or not api.frame(top, C.byref(frame)):
        return False
    p, q = W.POINT(client.left, client.top), W.POINT(client.right, client.bottom)
    if not api.to_screen(hwnd, C.byref(p)) or not api.to_screen(hwnd, C.byref(q)):
        return False
    inner = p.x, p.y, q.x, q.y
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    if inner != (x, y, x+w, y+h) or _rect(client) != (0, 0, w, h):
        return False  # mixed DPI/coordinate bases: leave Windows in control
    mon = api.monitor(top, 2)  # MONITOR_DEFAULTTONEAREST (also works offscreen)
    info = _MonitorInfo()
    info.cbSize = C.sizeof(info)
    if not mon or not api.info(mon, C.byref(info)):
        return False
    original = _rect(frame)
    fitted = _fit_frame(original, inner, _rect(info.rcMonitor), _rect(info.rcWork), root.minsize())
    if fitted is None:
        return False
    left, top_y, right, bottom = fitted
    width, height = right-left, bottom-top_y
    # SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER. An absolute
    # virtual-screen origin works equally on left/up secondary monitors.
    flags = 0x0004 | 0x0010 | 0x0200
    if width == frame.right-frame.left and height == frame.bottom-frame.top:
        flags |= 0x0001  # SWP_NOSIZE: placement alone makes it reachable
    return bool(api.position(top, None, left, top_y, width, height, flags))


def schedule_startup_fit(root):
    """Run at the first mapped idle, after Tk has created its decorated HWND."""
    def once():
        try:
            _fit_native(root, _User32())
        except (tk.TclError, OSError, AttributeError):
            pass  # WM or root disappeared; do not steal focus or retry later.

    if root.winfo_ismapped():
        root.after_idle(once)
        return

    # Toplevel bindings also receive descendant Map events. Use a dedicated
    # tag on this widget only, and remove only our own binding on first map.
    tag = f"DotStartupFit{id(root)}"
    def mapped(_event):
        root.bindtags(tuple(t for t in root.bindtags() if t != tag))
        root.unbind_class(tag, "<Map>")
        root.deletecommand(binding)
        root.after_idle(once)
    root.bindtags((tag, *root.bindtags()))
    binding = root.bind_class(tag, "<Map>", mapped)
