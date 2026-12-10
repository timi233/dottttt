"""Negative gate only. This file does not test Windows watcher support."""
from contextlib import ExitStack
import ctypes
import socket
import sys
import unittest
from unittest.mock import patch

import file_watch


_NATIVE_WINDOWS = sys.platform == "win32"


class UntrustedWorkspace:
    def __fspath__(self):
        raise AssertionError("unsupported platform consulted the supplied workspace")


class WindowsWatcherDisabledGate(unittest.TestCase):
    def assert_blocked_before_any_io(self):
        with ExitStack() as stack:
            for api, name in (
                (file_watch.os, "open"), (file_watch.os, "stat"), (file_watch.os, "lstat"),
                (file_watch.os, "mkdir"), (file_watch.sqlite3, "connect"),
                (socket, "create_connection"), (ctypes, "WinDLL"),
            ):
                stack.enter_context(patch.object(
                    api, name, create=True,
                    side_effect=AssertionError("unsupported Windows watcher started I/O"),
                ))
            with self.assertRaisesRegex(file_watch.WatchUnavailable, "only on Linux"):
                file_watch.FileWatch(UntrustedWorkspace())

    def test_simulated_windows_fails_before_path_coercion_or_io(self):
        with patch.object(file_watch.sys, "platform", "win32"):
            self.assert_blocked_before_any_io()

    @unittest.skipUnless(_NATIVE_WINDOWS, "Windows native disabled-gate evidence only")
    def test_native_windows_fails_before_path_coercion_or_io(self):
        self.assert_blocked_before_any_io()

    def test_shared_filename_policy_rejects_windows_namespace_and_alias_spellings(self):
        for value in (
            r"C:plan.txt", r"C:\plan.txt", r"\\server\share\plan.txt", r"\\?\C:\plan.txt",
            r"\\.\PIPE\plan.txt", r"\??\C:\plan.txt", "plan.txt:alternate",
            "plan.txt ", "plan.txt.", "plan~1.txt", "PLAN.txt", "conin$.txt", "com¹.txt",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                file_watch._filename(value)


if __name__ == "__main__":
    unittest.main()
