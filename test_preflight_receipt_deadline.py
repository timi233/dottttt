"""Test only browser witness collection; no service or browser policy change."""
import unittest
from unittest.mock import patch

from evidence.browser import preflight_receipt_deadline as gate


class FrozenPreflightRead(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.enterContext(patch.object(gate, "monotonic", lambda: self.now))
        self.enterContext(patch.object(gate, "sleep", self.advance))

    def advance(self, seconds):
        self.now += seconds

    def test_poll_collects_early_browser_value_after_five_seconds(self):
        # Transport observes the value just after the product deadline.
        def read():
            if self.now < 5.03:
                return None
            return 4922.0
        elapsed = gate.read_frozen_witness(read)
        self.assertGreater(self.now, 5)
        self.assertLess(self.now, 7)
        self.assertLessEqual(elapsed, gate.LIMIT_MS)

    def test_actual_late_value_is_not_reclassified_as_timely(self):
        value = gate.read_frozen_witness(lambda: 5070.0)
        with self.assertRaises(AssertionError):
            self.assertLessEqual(value, gate.LIMIT_MS)

    def test_no_value_has_bounded_read(self):
        with self.assertRaisesRegex(AssertionError, "7000ms"):
            gate.read_frozen_witness(lambda: None)
        self.assertLessEqual(self.now, gate.READ_TIMEOUT_MS / 1000)

    def test_value_returned_after_read_deadline_is_rejected(self):
        def read():
            self.advance(7.001)
            return 4922.0
        with self.assertRaisesRegex(AssertionError, "7000ms"):
            gate.read_frozen_witness(read)

    def test_invalid_measurements_fail_closed(self):
        for value in (True, -1.0, float("nan"), "4922"):
            with self.subTest(value=value), self.assertRaisesRegex(AssertionError, "invalid"):
                gate.read_frozen_witness(lambda: value)


if __name__ == "__main__":
    unittest.main()
