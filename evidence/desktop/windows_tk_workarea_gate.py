"""Read-only Windows source-Tk acceptance; deliberately independent of placement code."""
from dataclasses import dataclass

from evidence.desktop.windows_tk_hit_diagnostic import _User32


def encloses(outer, inner):
    if not outer or not inner:
        return False
    a, b, c, d = inner
    x, y, r, s = outer
    return x <= a < c <= r and y <= b < d <= s


@dataclass(frozen=True)
class Viewport:
    top: int
    work: tuple
    frame: tuple
    client: tuple

    def expected(self, nominal):
        """Only the large client may shrink, and only by measured nonclient cost."""
        w, h = nominal
        x, y, r, s = self.work
        a, b, c, d = self.frame
        e, f, g, i = self.client
        available = (r - x - ((c - a) - (g - e)), s - y - ((d - b) - (i - f)))
        if available[0] < 800 or available[1] < 600:
            raise AssertionError("work area cannot exercise both exact smaller viewports")
        if nominal not in ((990, 710), (800, 600), (700, 500)):
            raise AssertionError("unknown layout sample")
        return min(w, available[0]), min(h, available[1])

    def require(self, nominal):
        if not encloses(self.work, self.frame):
            raise AssertionError(f"decorated window exceeds OS work area: frame={self.frame}, work={self.work}")
        e, f, g, i = self.client
        actual, expected = (g - e, i - f), self.expected(nominal)
        if actual != expected:
            raise AssertionError(f"native client={actual}, expected={expected} for nominal={nominal}")


class WindowsGate:
    def __init__(self, root, api=None):
        self.api = _User32() if api is None else api
        self.root = root
        self.initial = self.measure()
        self.initial.require((990, 710))  # no test-issued size, move, focus, or retry

    def measure(self):
        api, root = self.api, self.root
        hwnd = root.winfo_id()
        if not api.owns(hwnd):
            raise AssertionError("unowned Tk client")
        top = api.top(hwnd)
        if not top or not api.owns(top):
            raise AssertionError("unowned Tk outer window")
        origin, size = api.client_basis(hwnd)
        if (origin, size) != ((root.winfo_rootx(), root.winfo_rooty()),
                              (root.winfo_width(), root.winfo_height())):
            raise AssertionError("native and Tk coordinate bases differ")
        (x, y), (w, h) = origin, size
        client = x, y, x + w, y + h
        frame = api.frame(top)
        monitor, work = api.monitor(top)
        if not encloses(frame, client) or not encloses(monitor, work):
            raise AssertionError("incoherent client, frame or monitor work area")
        return Viewport(top, work, frame, client)

    def require(self, nominal):
        actual = self.measure()
        if actual.top != self.initial.top or actual.work != self.initial.work:
            raise AssertionError("window or monitor work area changed during layout sample")
        actual.require(nominal)
        if actual.expected(nominal) != self.initial.expected(nominal):
            raise AssertionError("nonclient bounds no longer support initial expected size")

    def owned_hit(self, point):
        x, y = point
        if not encloses(self.initial.work, (x, y, x + 1, y + 1)):
            raise AssertionError("control point outside the native work area")
        hit = self.api.hit(point)
        if not hit or self.api.top(hit) != self.initial.top:
            raise AssertionError("control point does not hit this native top-level window")
