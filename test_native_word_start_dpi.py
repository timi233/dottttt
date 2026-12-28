"""Keep the native Word pair contract at realistic startup DPIs, independently.

A fresh Tk's natural widths at 120 DPI can differ even after the same later
font/theme/144-DPI operations. This is an environment witness: run the
existing full paired-Word case in a child after setting the private display's
startup DPI and destroying the seed root. The product constructs its own
fresh root with its initial named-font metrics; no widget sizes are patched.
"""
import os
from pathlib import Path
import subprocess
import sys
import unittest


WORD_CASE = "test_native_word_pair_output.NativePairedWord.test_native_exact_slot_save_cancel_and_context_switch"


def exercise_child():
    import tkinter as tk
    from unittest.mock import patch
    from test_native_recurring_hidpi import private_display

    private_display()
    seed = tk.Tk()
    seed.withdraw()
    previous = float(seed.tk.call("tk", "scaling"))
    try:
        seed.tk.call("tk", "scaling", 120 / 72)
    finally:
        seed.destroy()
    observations = []
    original_init = tk.Tk.__init__

    def inspect_start(root, *args, **kwargs):
        original_init(root, *args, **kwargs)
        # Read the new Tk interpreter without setting its own scale or fonts.
        observations.append(float(root.tk.call("tk", "scaling")))

    try:
        with patch.object(tk.Tk, "__init__", inspect_start):
            suite = unittest.defaultTestLoader.loadTestsFromName(WORD_CASE)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
        print("Native Word startup scaling observed:", observations, flush=True)
        if not observations or not 1.64 < observations[0] < 1.69:
            raise AssertionError("Word application root did not inherit native layout at 120 DPI")
        return result.testsRun == 1 and not result.skipped and result.wasSuccessful()
    finally:
        restore = tk.Tk()
        restore.withdraw()
        try:
            restore.tk.call("tk", "scaling", previous)
        finally:
            restore.destroy()


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeWordStartDPI(unittest.TestCase):
    def test_existing_full_native_word_case_constructed_at_120_dpi(self):
        from test_native_recurring_hidpi import display_metrics, private_display

        private_display()
        before = display_metrics()
        try:
            child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--fixture"],
                                   capture_output=True, text=True, timeout=60)
        finally:
            self.assertEqual(display_metrics(), before, "Word startup witness changed later Tk roots' metrics")
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertIn("Native Word startup scaling observed:", child.stdout)
        print(next(line for line in child.stdout.splitlines()
                   if line.startswith("Native Word startup scaling observed:")), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        raise SystemExit(0 if exercise_child() else 1)
    unittest.main()
