"""Portable contract for the scoped Win32 menu driver; not installed Windows UI evidence."""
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
            label, kind, command, submenu, *state = entries[index]
            row = ctypes.cast(ptr, ctypes.POINTER(smoke._MenuItemInfo)).contents
            self.assertEqual((row.cbSize, row.fMask, row.cch), (ctypes.sizeof(row), 0x147, 64))
            row.fType, row.wID, row.hSubMenu = kind, command, submenu
            row.fState = state[0] if state else 0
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
                     [(LABEL, 0x100, 11, 0)], [(LABEL, 0, 0xffffffff, 0)], [(LABEL, 0, 0x1000b, 0)],
                     [(*COMMAND, 3)], [COMMAND, ("unrelated", 0, 11, 0)],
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

class ScopedInstalledMenuDispatch(unittest.TestCase):
    good = ("unique_native_command_metadata", (51, 102, 1, 11))

    def dispatch(self, snapshots, *, live=None, hwnd=51, posted=1):
        proc = SimpleNamespace(pid=123, poll=Mock(return_value=live))
        u = SimpleNamespace(PostMessageW=Mock(return_value=posted))
        with patch.object(smoke.sys, "platform", "win32"), patch.dict(os.environ, GITHUB_ACTIONS="true"), \
             patch.object(smoke, "_installed_phone_menu_snapshot", side_effect=snapshots), \
             patch.object(smoke, "window", return_value=hwnd), \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            try:
                return smoke._dispatch_installed_phone_menu(proc), u.PostMessageW.call_args_list
            except AssertionError:
                return None, u.PostMessageW.call_args_list

    def test_unique_observed_command_dispatched_once(self):
        from unittest.mock import call
        self.assertEqual(self.dispatch([self.good]*2), (51, [call(51, 0x0111, 11, 0)]))
        self.assertEqual(self.dispatch([self.good]*2, posted=0), (None, [call(51, 0x0111, 11, 0)]))

    def test_absent_or_changed_owner_or_action_is_never_dispatched(self):
        bad = ("probe_unavailable", None)
        self.assertEqual(self.dispatch([bad]), (None, []))
        for changed in (bad, (self.good[0], (52, 102, 1, 11)), (self.good[0], (51, 203, 1, 11)),
                        (self.good[0], (51, 102, 0, 11)), (self.good[0], (51, 102, 1, 12))):
            self.assertEqual(self.dispatch([self.good, changed]), (None, []))
        self.assertEqual(self.dispatch([self.good]*2, live=0), (None, []))
        self.assertEqual(self.dispatch([self.good]*2, hwnd=99), (None, []))

    def test_nonhosted_dispatch_never_touches_a_window(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="false"), patch.object(smoke, "window") as win:
            with self.assertRaises(AssertionError):
                smoke._dispatch_installed_phone_menu(None)
            with self.assertRaises(AssertionError):
                smoke.exercise_installed_phone_panel(None, selected=False)
            win.assert_not_called()


class InstalledPhonePanelBoundary(unittest.TestCase):
    def run_panel(self, selected, *, other=False, parent=51, existing=False):
        proc = SimpleNamespace(pid=123, poll=lambda: None)
        main, panel = 51, 73
        title = "手机续聊设置检查" if selected else "手机续聊接入条件"
        wrong = "手机续聊接入条件" if selected else "手机续聊设置检查"
        state = {"opened": existing}
        def window(pid, label, *, window_class=None):
            self.assertEqual(pid, proc.pid)
            if label == "Dottttt · 个人助手":
                return main
            if state["opened"] and label == (wrong if other else title):
                self.assertIn(window_class, (None, "TkTopLevel"))
                return panel
            return None
        def enter(_proc):
            self.assertIs(_proc, proc)
            state["opened"] = True
            return main
        def close(hwnd, msg, w, l):
            self.assertEqual((hwnd, msg, w, l), (panel, 0x0010, 0, 0))
            state["opened"] = False
            return 1
        u = SimpleNamespace(GetWindow=Mock(return_value=parent), PostMessageW=Mock(side_effect=close))
        with patch.object(smoke.sys, "platform", "win32"), patch.dict(os.environ, GITHUB_ACTIONS="true"), \
             patch("builtins.print"), patch.object(smoke, "window", side_effect=window), \
             patch.object(smoke, "_dispatch_installed_phone_menu", side_effect=enter) as dispatch, \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            try:
                smoke.exercise_installed_phone_panel(proc, selected=selected)
                ok = True
            except AssertionError:
                ok = False
        return ok, dispatch.call_count, u.PostMessageW.call_count

    def test_blank_and_selected_panels_open_and_close_on_expected_owner(self):
        for selected in (True, False):
            self.assertEqual(self.run_panel(selected), (True, 1, 1))

    def test_wrong_prerequisite_or_wrong_owner_cannot_be_acknowledged(self):
        for selected in (True, False):
            self.assertEqual(self.run_panel(selected, existing=True), (False, 0, 0))
            self.assertEqual(self.run_panel(selected, other=True), (False, 1, 0))
            self.assertEqual(self.run_panel(selected, parent=52), (False, 1, 0))
