"""Synthetic Windows geometry facts; no window, native API or display used."""
import unittest
from unittest.mock import Mock, patch

from evidence.desktop import windows_tk_hit_diagnostic as hit


class NativeHitDiagnostic(unittest.TestCase):
    def setUp(self):
        self.api = Mock(spec=hit._User32)
        self.api.top.side_effect = {91: 19, 21: 19, 312: 75}.__getitem__
        self.api.owns.side_effect = lambda window: window in (91, 19)
        self.api.client_basis.return_value = ((0, 60), (990, 710))
        self.api.virtual_screen.return_value = (-800, 0, 1024, 768)
        self.api.monitor.return_value = ((0, 0, 1024, 768), (0, 0, 1024, 728))

    def classify(self, point=(757, 753), basis=((0, 60), (990, 710))):
        return hit._classify(self.api, 91, basis, point)

    def test_work_area_may_exclude_a_mapped_client_point(self):
        self.api.hit.return_value = 312
        self.assertEqual(self.classify(),
                         "windows_tk_basis=matched, virtual_screen=inside, tk_client=inside, "
                         "root_monitor=inside, work_area=outside, native_top_hit=other")

    def test_owned_and_no_hit_are_distinct_and_boundaries_are_exclusive(self):
        self.api.hit.return_value = 21
        self.assertTrue(self.classify((757, 727)).endswith("work_area=inside, native_top_hit=owned"))
        self.api.hit.return_value = None
        self.assertEqual(self.classify((757, 768)),
                         "windows_tk_basis=matched, virtual_screen=outside, tk_client=inside, "
                         "root_monitor=outside, work_area=outside, native_top_hit=none")
        self.api.monitor.return_value = (None, None)
        self.assertTrue(self.classify().endswith("root_monitor=unavailable, work_area=unavailable, native_top_hit=none"))

    def test_different_basis_or_wrong_owner_does_not_query_other_windows(self):
        self.assertEqual(self.classify(basis=((0, 10), (990, 710))), "windows_tk_basis=mismatch")
        self.api.hit.assert_not_called()
        self.api.monitor.assert_not_called()
        self.api.owns.side_effect = None
        self.api.owns.return_value = False
        self.assertEqual(self.classify(), "windows_hit=unavailable")
        self.api.client_basis.assert_called_once()

    def test_platform_guard_and_categorical_unavailability(self):
        root = Mock()
        with patch.object(hit.sys, "platform", "linux"), patch.object(hit, "_User32") as native:
            self.assertEqual(hit.describe_windows_tk_hit(root, 0, 0), "windows_hit=not_applicable")
            native.assert_not_called()
        with patch.object(hit.sys, "platform", "win32"), \
                patch.object(hit, "_User32", side_effect=OSError("don't expose an operating system error")):
            self.assertEqual(hit.describe_windows_tk_hit(root, -(2**31) - 1, 0), "windows_hit=unavailable")
            self.assertEqual(hit.describe_windows_tk_hit(root, 0, 0), "windows_hit=unavailable")


if __name__ == "__main__":
    unittest.main()
