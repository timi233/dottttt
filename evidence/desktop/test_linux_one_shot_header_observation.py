"""Read-only X11 tree snapshots; never launches the app, a peer or an X server."""
import sys
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", list(sys.path)):
    from evidence.desktop import linux_native_one_shot_external as driver
    from private_x11_controls import W


WINDOW = W(1, 0, 0, 0, 740, 500)
HEAD = 4194340
HISTORY = W(10, 9, 185, 65, 530, 245)
BASE = (
    W(2, 1, 0, 0, 725, 460), W(3, 2, 0, 0, 180, 460),
    W(4, 2, 180, 0, 545, 460), W(5, 3, 0, 40, 170, 350),
    W(HEAD, 4, 185, 5, 535, 38), W(8, 4, 185, 330, 535, 75),
    W(9, 4, 185, 65, 535, 245), HISTORY, W(11, 9, 715, 65, 5, 245),
)
MAPPED = (W(12, HEAD, 185, 5, 400, 38), W(13, HEAD, 600, 5, 100, 38))


def display(*snapshots):
    x = Mock()
    x.window.return_value = WINDOW
    x.children.side_effect = snapshots
    return x


def observe(x):
    return driver.wait_copy(x, lambda: driver.layout(x)[2],
                            lambda s: s == "original question and reply",
                            "original reply", reject="other thread")


class HeaderObservation(unittest.TestCase):
    def test_only_fully_mapped_tree_can_supply_history(self):
        x = display(BASE, BASE + MAPPED)
        with patch.object(driver, "copy_text", return_value="original question and reply") as copy:
            self.assertTrue(observe(x))
            copy.assert_called_once_with(x, HISTORY, False)
        self.assertEqual(x.children.call_count, 2)

    def test_missing_header_expires_at_original_deadline_without_input(self):
        x = display(BASE)
        x.children.side_effect = None
        x.children.return_value = BASE
        # Time starts at 100; exactly 106 is outside the existing six seconds.
        with patch.object(driver.qa.time, "monotonic", side_effect=[100, 100, 106]), \
             patch.object(driver.qa.time, "sleep") as delay, patch.object(driver, "copy_text") as copy:
            with self.assertRaisesRegex(RuntimeError, "Timed out: original reply"):
                observe(x)
            copy.assert_not_called()
            delay.assert_called_once_with(.12)
        self.assertEqual(x.children.call_count, 1)

    def test_mapped_malformed_header_still_fails_without_another_poll(self):
        x = display(BASE + MAPPED[:1])
        with patch.object(driver, "copy_text") as copy:
            with self.assertRaisesRegex(RuntimeError, "model action not visible"):
                observe(x)
            copy.assert_not_called()
        self.assertEqual(x.children.call_count, 1)

    def test_other_conversation_and_clipboard_errors_are_not_retried(self):
        for error in (False, True):
            with self.subTest(error=error):
                x = display(BASE + MAPPED)
                with patch.object(driver, "copy_text", return_value="other thread",
                                  side_effect=KeyError(4194340) if error else None) as copy:
                    with self.assertRaisesRegex(KeyError if error else RuntimeError,
                                                "4194340" if error else "other-thread answer"):
                        observe(x)
                    copy.assert_called_once_with(x, HISTORY, False)
                self.assertEqual(x.children.call_count, 1)
