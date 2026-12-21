"""Synthetic geometry oracle tests, not evidence from a native Windows session."""
import unittest
from unittest.mock import Mock

from evidence.desktop.windows_tk_hit_diagnostic import _User32
from evidence.desktop.windows_tk_workarea_gate import WindowsGate


class NativeAreaOracle(unittest.TestCase):
    def setUp(self):
        self.api, self.root = Mock(spec=_User32), Mock()
        self.root.winfo_id.return_value = 91
        self.api.owns.side_effect = lambda h: h in (91, 19)
        self.api.top.side_effect = lambda h: {91: 19, 21: 19, 312: 75}.get(h)
        self.api.hit.return_value = 21
        self.area()

    def area(self, work=(0, 0, 1024, 720), monitor=(0, 0, 1024, 768)):
        self.api.monitor.return_value = monitor, work

    def window(self, left=0, top=0, width=990, height=681):
        # Outer decoration: 8 px each side, 31 px above and 8 px below.
        x, y = left + 8, top + 31
        self.api.frame.return_value = left, top, x + width + 8, y + height + 8
        self.api.client_basis.return_value = (x, y), (width, height)
        for name, value in (("rootx", x), ("rooty", y), ("width", width), ("height", height)):
            getattr(self.root, "winfo_" + name).return_value = value

    def gate(self):
        return WindowsGate(self.root, self.api)

    def test_original_off_workarea_origin_and_unnecessarily_small_default_fail(self):
        self.window(156, 156, 990, 710)  # original Tk client origin (164,187)
        with self.assertRaisesRegex(AssertionError, "exceeds OS work area"):
            self.gate()
        self.window(height=680)  # one pixel smaller than independently required
        with self.assertRaisesRegex(AssertionError, "expected="):
            self.gate()

    def test_large_clamp_then_both_small_clients_exact_no_reposition(self):
        self.window()
        gate = self.gate()
        for nominal in ((990, 710), (800, 600), (700, 500), (990, 710)):
            with self.subTest(nominal=nominal):
                w, h = gate.initial.expected(nominal)
                self.window(width=w, height=h)
                gate.require(nominal)
                gate.owned_hit((w, h))
                self.window(width=w-1, height=h)
                with self.assertRaisesRegex(AssertionError, "expected="):
                    gate.require(nominal)

    def test_ample_negative_monitor_requires_full_size_and_work_offset(self):
        self.area((-1590, -80, -20, 860), (-1600, -100, 0, 900))
        self.window(-1550, -60, 990, 710)
        self.gate().owned_hit((-1500, 50))
        self.window(-1550, -60, 990, 700)
        with self.assertRaisesRegex(AssertionError, "expected="):
            self.gate()
        self.area((-900, -80, -20, 860), (-1600, -100, 0, 900))
        self.window(-900, -60, 864, 710)
        self.assertEqual(self.gate().initial.expected((990, 710)), (864, 710))

    def test_wrong_top_missing_monitor_bad_basis_or_external_hit_fail(self):
        self.window()
        gate = self.gate()
        self.api.hit.return_value = 312
        with self.assertRaisesRegex(AssertionError, "native top-level"):
            gate.owned_hit((494, 715))
        self.api.hit.return_value = None
        with self.assertRaisesRegex(AssertionError, "native top-level"):
            gate.owned_hit((901, 719))
        with self.assertRaisesRegex(AssertionError, "outside"):
            gate.owned_hit((901, 720))
        self.area(None, None)
        with self.assertRaisesRegex(AssertionError, "incoherent"):
            self.gate()
        self.root.winfo_rooty.return_value = 48
        with self.assertRaisesRegex(AssertionError, "coordinate bases"):
            self.gate()
        self.api.owns.side_effect = lambda h: h == 91
        with self.assertRaisesRegex(AssertionError, "unowned"):
            self.gate()

    def test_undersized_work_area_is_not_skip_or_permission_for_smaller_fixture(self):
        self.area((0, 0, 810, 638))
        self.window(width=794, height=599)
        with self.assertRaisesRegex(AssertionError, "both exact"):
            self.gate()


if __name__ == "__main__":
    unittest.main()
