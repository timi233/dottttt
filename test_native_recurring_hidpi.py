"""Real recurring-dialog coverage at 144 DPI without leaking scaling across tests."""
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest


CASES = (
    "test_native_recurring_readability.RecurringReadability.test_exact_selected_plan_and_buttons_across_three_native_widths",
    "test_native_recurring_readability.RecurringReadability.test_maximum_title_full_text_and_native_targets",
    "test_native_recurring_status_uncertain.NativeRecurringStatusUncertain.test_real_stop_commit_lost_reply_only_target_is_uncertain",
)


def private_display():
    from evidence.desktop.frozen_unix_acceptance import loopback_only_linux, verified_unix_display

    loopback_only_linux()
    address = os.environ.get("DISPLAY", "")
    match = re.fullmatch(r"(?::|127\.0\.0\.1:)([1-9][0-9]{0,3}|0)", address)
    if not match:
        raise AssertionError("May only set Tk scaling on a private local fixture display")
    if address.startswith(":"):
        verified_unix_display(match[1], os.environ)


def display_metrics():
    import tkinter as tk

    root = tk.Tk()
    try:
        root.withdraw()
        return (float(root.tk.call("tk", "scaling")), root.winfo_screenwidth(),
                root.winfo_screenmmwidth(), root.winfo_screenheight(), root.winfo_screenmmheight())
    finally:
        root.destroy()


def exercise_child():
    from unittest.mock import patch
    import unix_launcher

    private_display()
    real = unix_launcher._initialize_tk
    observed = []

    def scale(*args):
        tk, root = real(*args)
        root.tk.call("tk", "scaling", 2.0)
        observed.append(float(root.tk.call("tk", "scaling")))
        return tk, root

    # These names execute the already-existing full native HTTP/SQLite
    # cases, including their unmodified geometry and mutation assertions.
    with patch.object(unix_launcher, "_initialize_tk", scale):
        suite = unittest.defaultTestLoader.loadTestsFromNames(CASES)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("Native recurring dialogue scale observations:", observed, flush=True)
    if len(observed) != len(CASES) or not all(1.9 < value < 2.1 for value in observed):
        raise AssertionError("Each real application root must use 144 DPI")
    return result.testsRun == len(CASES) and not result.skipped and result.wasSuccessful()


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeRecurringHiDPI(unittest.TestCase):
    def test_original_recurring_dialog_cases_at_144_dpi(self):
        private_display()
        before = display_metrics()
        try:
            child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--fixture"],
                                   capture_output=True, text=True, timeout=40)
        finally:
            self.assertEqual(display_metrics(), before, "Child must not change later Tk roots' display metrics")
        print("Recurring parent display unchanged:", before, flush=True)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertIn("Native recurring dialogue scale observations:", child.stdout)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        raise SystemExit(0 if exercise_child() else 1)
    unittest.main()
