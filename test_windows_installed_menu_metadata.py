"""Portable contract for the read-only Win32 menu witness, not a Windows UI test."""
import ctypes
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from windows import windows_smoke as smoke

LABEL = "手机续聊设置检查(&D)"
COMMAND = (LABEL, 0, 11, 0)


class InstalledMenuMetadata(unittest.TestCase):
    def snap(self, entries, *, hwnd=(0x1234, 0x1234), status=(None, None), menus=(0x100001234,)*2):
        def read(menu, index, by_position, ptr):
            self.assertEqual((menu, by_position), (menus[0], True))
            if entries[index] is None:
                return 0
            label, kind, command, submenu = entries[index]
            row = ctypes.cast(ptr, ctypes.POINTER(smoke._MenuItemInfo)).contents
            self.assertEqual((row.cbSize, row.fMask, row.cch), (ctypes.sizeof(row), 0x146, 64))
            row.fType, row.wID, row.hSubMenu = kind, command, submenu
            data = ctypes.create_unicode_buffer(label[:row.cch-1])
            ctypes.memmove(row.dwTypeData, data, ctypes.sizeof(data))
            return 1

        u = SimpleNamespace(GetMenu=Mock(side_effect=menus), GetMenuItemCount=Mock(return_value=len(entries)),
                            GetMenuItemInfoW=Mock(side_effect=read))
        proc = SimpleNamespace(pid=123, poll=Mock(side_effect=status))
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch.object(smoke, "window", side_effect=hwnd) as owned, \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            result = smoke.observe_installed_phone_menu(proc)
        for call in owned.call_args_list:
            self.assertEqual(call.args, (proc.pid, "Dottttt · 个人助手"))
        return result

    def test_unique_leaf_and_fail_closed_alternatives(self):
        service = ("本机服务", 0, 0, 33)
        self.assertEqual(self.snap([service, COMMAND]), "unique_native_command_metadata")
        for rows in ([], [COMMAND, COMMAND], [(LABEL, 0, 0, 0)], [(LABEL, 0, 11, 33)],
                     [(LABEL, 0x100, 11, 0)], [(LABEL, 0, 0xffffffff, 0)],
                     [(LABEL.replace("&", ""), 0, 11, 0)], [(LABEL + "x"*100, 0, 11, 0)]):
            with self.subTest(rows=rows):
                self.assertEqual(self.snap(rows), "no_unique_exact_command")

    def test_unreadable_or_unstable_snapshot_never_passes(self):
        for rows, kw in (([COMMAND, None], {}), ([COMMAND]*9, {}), ([COMMAND], {"menus": (42, 43)}),
                         ([COMMAND], {"hwnd": (42, 43)}), ([COMMAND], {"status": (None, 0)})):
            with self.subTest(kw=kw):
                self.assertEqual(self.snap(rows, **kw), "probe_unavailable")

    def test_not_hosted_does_not_touch_gui(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="false"):
            self.assertEqual(smoke.observe_installed_phone_menu(None), "probe_unavailable")
