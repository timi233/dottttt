"""Portable contract for the scoped Win32 menu driver; not installed Windows UI evidence."""
import ctypes
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from windows import installed_checklist_clipboard as clipboard
from windows import windows_smoke as smoke

LABEL = "手机续聊设置检查(&D)"
COMMAND = (LABEL, 0, 11, 0)


class InstalledMonitorWorkArea(unittest.TestCase):
    def test_signed_monitor_coordinates_and_proven_work_area_not_main_screen(self):
        monitor = (-1500, -300, 0, 600)
        work = (-1480, -280, -5, 550)
        self.assertEqual(smoke._installed_work_area_state(work, work, monitor), "contained")
        self.assertEqual(smoke._installed_work_area_state((-1450, -280, -5, 551), work, monitor),
                         "outside_work_area")
        self.assertEqual(smoke._installed_work_area_state(work, (-1501, -280, -5, 550), monitor),
                         "geometry_not_proved")

    def test_read_only_probe_restores_dpi_and_rechecks_process_window(self):
        def put_rect(_hwnd, ptr):
            rect = ptr._obj
            rect.left, rect.top, rect.right, rect.bottom = (0, 10, 1000, 710)
            return 1

        def put_info(_monitor, ptr):
            info = ptr._obj
            self.assertEqual(info.size, ctypes.sizeof(info))
            info.monitor.right, info.monitor.bottom = (1024, 768)
            info.work.right, info.work.bottom = (1024, 720)
            return 1

        for handles, available, expected in (((57, 57), 1, "contained"),
                                              ((57, 65), 1, "geometry_not_proved"),
                                              ((57,), 0, "geometry_not_proved")):
            with self.subTest(handles=handles, available=available):
                native = SimpleNamespace(SetThreadDpiAwarenessContext=Mock(side_effect=(88, 99)),
                                         GetWindowRect=Mock(side_effect=put_rect),
                                         MonitorFromWindow=Mock(return_value=available),
                                         GetMonitorInfoW=Mock(side_effect=put_info))
                proc = SimpleNamespace(pid=123, poll=lambda: None)
                with patch.object(smoke.sys, "platform", "win32"), \
                     patch.object(smoke, "window", side_effect=handles) as scoped, \
                     patch.object(ctypes, "WinDLL", return_value=native, create=True):
                    self.assertEqual(smoke.observe_installed_work_area(proc), expected)
                self.assertEqual([item.args for item in scoped.call_args_list],
                                 [(123, "Dottttt · 个人助手")] * len(handles))
                native.MonitorFromWindow.assert_called_once_with(57, 0)
                self.assertEqual(native.SetThreadDpiAwarenessContext.call_count, 2)
                self.assertEqual(native.SetThreadDpiAwarenessContext.call_args.args, (88,))


class InstalledMenuMetadata(unittest.TestCase):
    def snap(self, entries, *, hwnd=(0x1234, 0x1234), status=(None, None), menus=(0x100001234,)*2,
             raw=False, counts=None, last_error=None):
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

        counter = Mock(return_value=len(entries)) if counts is None else Mock(side_effect=counts)
        u = SimpleNamespace(GetMenu=Mock(side_effect=menus), GetMenuItemCount=counter,
                            GetMenuItemInfoW=Mock(side_effect=read))
        proc = SimpleNamespace(pid=123, poll=Mock(side_effect=status))
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch.object(smoke, "window", side_effect=hwnd) as owned, \
             patch.object(smoke, "_menu_last_error", return_value=last_error), \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            result = (smoke._installed_phone_menu_snapshot(proc) if raw
                      else smoke.observe_installed_phone_menu(proc))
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

    def test_only_real_initial_absence_has_a_waitable_phase(self):
        self.assertEqual(self.snap([], menus=(0, 0), raw=True), ("menu_not_attached", None))
        changed = self.snap([], menus=(0, 0), hwnd=(51, 52), raw=True)
        self.assertEqual(changed[:2], ("probe_unavailable", None))
        self.assertEqual(smoke._menu_probe_detail(changed), " [stage=window-changed-without-menu]")
        self.assertEqual(self.snap([("本机服务", 0, 0, 33)], raw=True),
                         ("exact_command_missing", None, (0x1234, 0x100001234)))
        self.assertEqual(self.snap([COMMAND, COMMAND], raw=True), ("ambiguous_exact_command", None))
        self.assertEqual(self.snap([(*COMMAND, 3)], raw=True), ("ineligible_exact_command", None))
        self.assertEqual(self.snap([(LABEL, 0, 11, 33)], raw=True), ("ineligible_exact_command", None))
        self.assertEqual(self.snap([COMMAND, ("unrelated", 0, 11, 0)], raw=True),
                         ("duplicate_native_command_id", None))

    def test_diagnostics_distinguish_original_native_failures_without_handles_or_labels(self):
        for rows, kwargs, expected in (
                ([COMMAND], {"status": (0,)}, "stage=process-exited-before-read"),
                ([COMMAND], {"hwnd": (0,)}, "stage=window-unavailable"),
                ([], {"menus": (0,), "status": (None, 1)}, "stage=process-exited-without-menu"),
                ([COMMAND], {"counts": (-1,), "last_error": 1401},
                 "stage=initial-count-invalid, count=-1, winerror=1401"),
                ([COMMAND]*9, {}, "stage=initial-count-invalid, count=9"),
                ([COMMAND, None], {"last_error": 87}, "stage=row-read-failed, count=2, index=1, winerror=87"),
                ([COMMAND], {"status": (None, 0)}, "stage=process-exited-after-read, count=1"),
                ([COMMAND], {"hwnd": (51, 52)}, "stage=window-changed-after-read, count=1"),
                ([COMMAND], {"menus": (102, 103)}, "stage=menu-changed-after-read, count=1"),
                ([COMMAND], {"counts": (1, 2)}, "stage=final-count-changed, count=1, after_count=2"),
                ([COMMAND], {"counts": (1, -1), "last_error": 1401},
                 "stage=final-count-changed, count=1, after_count=-1, winerror=1401"),
        ):
            with self.subTest(expected=expected):
                result = self.snap(rows, raw=True, **kwargs)
                self.assertEqual(result[:2], ("probe_unavailable", None))
                self.assertEqual(smoke._menu_probe_detail(result), " [" + expected + "]")

    def test_diagnostic_only_renders_allowlisted_categories_and_numeric_facts(self):
        self.assertEqual(smoke._menu_probe_detail(("probe_unavailable", None,
                         ("private title", 2, 1, 3, 4))), "")
        self.assertEqual(smoke._menu_probe_detail(("probe_unavailable", None,
                         ("row-read-failed", "private path", 9, False, -2))), " [stage=row-read-failed]")
        self.assertEqual(smoke._menu_probe_detail(("probe_unavailable", None)), "")

    def test_not_hosted_does_not_touch_gui(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="false"):
            self.assertEqual(smoke.observe_installed_phone_menu(None), "probe_unavailable")

class ScopedInstalledMenuDispatch(unittest.TestCase):
    good = ("unique_native_command_metadata", (51, 102, 1, 11))

    def dispatch(self, snapshots, *, live=None, hwnd=51, posted=1, expected_hwnd=None):
        proc = SimpleNamespace(pid=123, poll=Mock(return_value=live))
        u = SimpleNamespace(PostMessageW=Mock(return_value=posted))
        with patch.object(smoke.sys, "platform", "win32"), patch.dict(os.environ, GITHUB_ACTIONS="true"), \
             patch.object(smoke, "_installed_phone_menu_snapshot", side_effect=snapshots), \
             patch.object(smoke, "window", return_value=hwnd), \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            try:
                return smoke._dispatch_installed_phone_menu(proc, expected_hwnd=expected_hwnd), u.PostMessageW.call_args_list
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
        self.assertEqual(self.dispatch([self.good], expected_hwnd=99), (None, []))

    def test_nonhosted_dispatch_never_touches_a_window(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="false"), patch.object(smoke, "window") as win:
            with self.assertRaises(AssertionError):
                smoke._dispatch_installed_phone_menu(None)
            with self.assertRaises(AssertionError):
                smoke.exercise_installed_phone_panel(None, selected=False)
            win.assert_not_called()


class InitialMenuReadiness(unittest.TestCase):
    good = ScopedInstalledMenuDispatch.good
    missing = ("exact_command_missing", None, (51,102))
    unattached = ("menu_not_attached", None)

    def exercise(self, observations, *, limit=.25, owners=None, expected=None, after=None):
        # The driver and its wait/dispatch boundary are the actual functions;
        # these fake Win32 snapshots are not Windows UI acceptance.
        clock = SimpleNamespace(now=0., sleeps=[])
        def sleep(duration):
            self.assertGreater(duration, 0)
            self.assertLessEqual(duration, .08)
            clock.sleeps.append(duration)
            clock.now += duration
        portable_time = SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)
        began = portable_time.monotonic()
        results = iter(observations)
        def read(child):
            self.assertIs(child, proc)
            result = next(results)
            if after is not None:
                after(result, clock)
            return result

        proc = SimpleNamespace(pid=123, poll=lambda: None)
        u = SimpleNamespace(PostMessageW=Mock(return_value=1))
        native_read = Mock(side_effect=read)
        owner_read = Mock(return_value=51) if owners is None else Mock(side_effect=owners)
        with patch.object(smoke.sys, "platform", "win32"), patch.dict(os.environ, GITHUB_ACTIONS="true"), \
             patch.object(smoke, "time", portable_time), patch.object(smoke, "window", owner_read), \
             patch.object(smoke, "_installed_phone_menu_snapshot", native_read), \
             patch.object(ctypes, "WinDLL", return_value=u, create=True), patch("builtins.print") as diagnostics:
            try:
                hwnd = smoke._dispatch_installed_phone_menu(proc, expected_hwnd=expected, deadline=began+limit)
                error = None
            except AssertionError as exc:
                hwnd, error = None, str(exc)
        return hwnd, u.PostMessageW.call_args_list, native_read.call_count, portable_time.monotonic()-began, error, diagnostics

    def test_initial_attach_waits_then_dispatches_once_after_two_identical_valid_reads(self):
        hwnd, posts, reads, elapsed, error, _ = self.exercise([self.unattached, self.missing, self.good, self.good])
        self.assertEqual((hwnd, posts, reads, error), (51, [call(51, 0x0111, 11, 0)], 4, None))
        self.assertAlmostEqual(elapsed, .16)

    def test_real_clock_actual_metadata_reader_observes_attach_and_exact_command(self):
        # Simulated native API, actual ctypes MENUITEMINFO reading and
        # wall-clock waiter. No menu command is issued in the missing phases.
        rows = [("本机服务", 0, 0, 33), COMMAND]
        def read(menu, index, by_position, ptr):
            self.assertEqual((menu, by_position), (102, True))
            label, kind, command, submenu = rows[index]
            row = ctypes.cast(ptr, ctypes.POINTER(smoke._MenuItemInfo)).contents
            row.fType, row.wID, row.hSubMenu, row.fState = kind, command, submenu, 0
            data = ctypes.create_unicode_buffer(label)
            ctypes.memmove(row.dwTypeData, data, ctypes.sizeof(data))
            return 1

        native = SimpleNamespace(
            GetMenu=Mock(side_effect=[0, 102, 102, 102, 102, 102, 102]),
            GetMenuItemCount=Mock(side_effect=[1, 1, 2, 2, 2, 2]),
            GetMenuItemInfoW=Mock(side_effect=read),
            PostMessageW=Mock(return_value=1))
        proc = SimpleNamespace(pid=123, poll=lambda: None)
        with (patch.object(smoke.sys, "platform", "win32"),
              patch.dict(os.environ, GITHUB_ACTIONS="true"),
              patch.object(smoke, "window", return_value=51),
              patch.object(ctypes, "WinDLL", return_value=native, create=True),
              patch("builtins.print") as diagnostics):
            began = smoke.time.monotonic()
            self.assertEqual(smoke._dispatch_installed_phone_menu(proc, deadline=began+2), 51)
            elapsed = smoke.time.monotonic()-began
        self.assertGreaterEqual(elapsed, .15)
        self.assertLess(elapsed, 2)
        self.assertEqual(native.GetMenu.call_count, 7)
        self.assertEqual(native.GetMenuItemCount.call_count, 6)
        self.assertEqual(native.GetMenuItemInfoW.call_count, 5)
        native.PostMessageW.assert_called_once_with(51, 0x0111, 11, 0)
        diagnostics.assert_called_once()

    def test_never_attached_stops_at_original_deadline_without_posting(self):
        for absent in (self.unattached,self.missing):
            with self.subTest(phase=absent[0]):
                hwnd, posts, reads, elapsed, error, _ = self.exercise([absent]*4,limit=.25)
                self.assertEqual((hwnd, posts, reads), (None,[],4))
                self.assertAlmostEqual(elapsed,.25)
                self.assertIn(absent[0],error)

    def test_malformed_ambiguous_disabled_duplicate_metadata_not_waited_out(self):
        for phase in ("probe_unavailable", "ambiguous_exact_command", "ineligible_exact_command",
                      "duplicate_native_command_id", "no_unique_exact_command"):
            with self.subTest(phase=phase):
                hwnd, posts, reads, elapsed, error, _ = self.exercise([(phase,None),self.good, self.good])
                self.assertEqual((hwnd,posts,reads,elapsed),(None,[],1,0.))
                self.assertIn(phase,error)

    def test_detailed_unavailable_is_not_a_new_waitable_state_or_a_dispatch_receipt(self):
        for reason in ("row-read-failed", "final-count-changed", "window-changed-after-read",
                       "menu-changed-after-read", "initial-count-invalid"):
            with self.subTest(reason=reason):
                unavailable = smoke._menu_probe_failure(reason, count=1, last_error=1401)
                hwnd, posts, reads, elapsed, error, _ = self.exercise([unavailable, self.good, self.good])
                self.assertEqual((hwnd, posts, reads, elapsed), (None, [], 1, 0.))
                self.assertIn("initial probe_unavailable [stage=" + reason, error)
                self.assertIn("winerror=1401", error)
                self.assertIn("polls=1; elapsed_ms=0", error)
                hwnd, posts, reads, elapsed, error, _ = self.exercise([self.good, unavailable, self.good])
                self.assertEqual((hwnd, posts, reads, elapsed), (None, [], 2, 0.))
                self.assertIn("second probe_unavailable [stage=" + reason, error)

    def test_owner_replacement_or_metadata_change_after_readiness_never_dispatches(self):
        hwnd, posts, reads, elapsed, _, _ = self.exercise([self.unattached,self.good, self.good],owners=[51,51,52])
        self.assertEqual((hwnd,posts,reads,elapsed), (None,[],1,.08))
        hwnd, posts, reads, elapsed, _, _ = self.exercise([self.good, self.good],expected=99)
        self.assertEqual((hwnd,posts,reads,elapsed), (None,[],0,0.))
        for changed in (self.missing, (self.good[0],(51,103,1,11)),(self.good[0],(51,102,1,12)),
                        (self.good[0],(52,102,1,11))):
            with self.subTest(changed=changed):
                hwnd,posts,reads,elapsed,_,_=self.exercise([self.missing,self.good,changed,self.good])
                self.assertEqual((hwnd,posts,reads,elapsed),(None,[],3,.08))

    def test_already_attached_menu_cannot_be_replaced_or_detached_while_waiting(self):
        for changed in (self.unattached, ("exact_command_missing",None,(51,103)),
                        ("exact_command_missing",None,(52,102)), (self.good[0],(51,103,1,11))):
            with self.subTest(changed=changed):
                hwnd,posts,reads,_,_,_=self.exercise([self.missing,changed,self.good, self.good])
                self.assertEqual((hwnd,posts,reads),(None,[],2))

    def test_final_second_valid_observation_cannot_send_after_deadline(self):
        def expire(result,clock):
            if result==self.good:
                clock.now+=.10
        hwnd,posts,reads,elapsed,error,_=self.exercise([self.missing,self.good, self.good],limit=.25,after=expire)
        self.assertEqual((hwnd,posts,reads),(None,[],3))
        self.assertGreaterEqual(elapsed,.25)
        self.assertIn("deadline",error)


class InstalledPhonePanelBoundary(unittest.TestCase):
    def run_panel(self, selected, *, other=False, parent=51, existing=False, hosted=False):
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
        def enter(_proc, *, deadline):
            self.assertIs(_proc, proc)
            self.assertGreater(deadline, smoke.time.monotonic())
            self.assertLessEqual(deadline-smoke.time.monotonic(), 25)
            state["opened"] = True
            return main
        def close(hwnd, msg, w, l):
            self.assertEqual((hwnd, msg, w, l), (panel, 0x0010, 0, 0))
            state["opened"] = False
            return 1
        u = SimpleNamespace(GetWindow=Mock(return_value=parent), PostMessageW=Mock(side_effect=close))
        with patch.object(smoke.sys, "platform", "win32"), \
             patch.dict(os.environ, GITHUB_ACTIONS="true",
                        RUNNER_ENVIRONMENT="github-hosted" if hosted else "self-hosted"), \
             patch("builtins.print"), patch.object(smoke, "window", side_effect=window), \
             patch.object(smoke, "_dispatch_installed_phone_menu", side_effect=enter) as dispatch, \
             patch.object(smoke, "_verify_installed_checklist") as result, \
             patch.object(ctypes, "WinDLL", return_value=u, create=True):
            try:
                smoke.exercise_installed_phone_panel(proc, selected=selected)
                ok = True
            except AssertionError:
                ok = False
        expected_reads = int(ok and selected and hosted)
        self.assertEqual(result.call_count, expected_reads)
        if expected_reads:
            self.assertEqual(result.call_args.args[:2], (proc, panel))
        return ok, dispatch.call_count, u.PostMessageW.call_count

    def test_blank_and_selected_panels_open_and_close_on_expected_owner(self):
        for selected in (True, False):
            for hosted in (True, False):
                self.assertEqual(self.run_panel(selected, hosted=hosted), (True, 1, 1))

    def test_wrong_prerequisite_or_wrong_owner_cannot_be_acknowledged(self):
        for selected in (True, False):
            self.assertEqual(self.run_panel(selected, existing=True), (False, 0, 0))
            self.assertEqual(self.run_panel(selected, other=True), (False, 1, 0))
            self.assertEqual(self.run_panel(selected, parent=52), (False, 1, 0))


class ScopedChecklistMenuDriver(unittest.TestCase):
    def run_driver(self, *, failure=False, result=clipboard.DIRECTORY_NOT_PROVED):
        native = {
            (smoke._COPY_CHECKLIST, False): 8,
            (smoke._CHECK_LOCAL, True): 7,
            (smoke._COPY_CHECKLIST, True): 8,
            (smoke._COPY_OK, True): 8,
            (smoke._COPY_FAILED, True): 8 if failure else None,
        }
        proc = SimpleNamespace(pid=123, poll=lambda: None)
        owned = lambda: 51
        actual = []
        invoked = []

        def status(child, panel_owner, name, *, enabled):
            self.assertIs(child, proc)
            self.assertIs(panel_owner, owned)
            actual.append((name, enabled, tuple(invoked)))
            cmd = native[name, enabled]
            return ("unique_native_command_metadata", (51,102,cmd,cmd)) if cmd else ("exact_command_missing",None)

        def post(hwnd, msg, cmd, param):
            self.assertEqual((hwnd, msg, param), (51, 0x0111, 0))
            invoked.append(cmd)
            return 1

        def read(argv, **kw):
            self.assertEqual(invoked, [7, 8])
            self.assertIn((smoke._COPY_OK, True, (7, 8)), actual)
            self.assertEqual(argv[-2:], ["123", "51"])
            self.assertEqual(kw["timeout"], 8)
            self.assertEqual(kw["stdout"], smoke.subprocess.DEVNULL)
            self.assertEqual(kw["stderr"], smoke.subprocess.DEVNULL)
            return SimpleNamespace(returncode=result)

        with patch.object(smoke.sys, "platform", "win32"), \
             patch.dict(os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"), \
             patch.object(smoke, "_installed_menu_snapshot", side_effect=status), \
             patch.object(ctypes, "WinDLL", return_value=SimpleNamespace(PostMessageW=Mock(side_effect=post)), create=True), \
             patch.object(smoke.subprocess, "run", side_effect=read) as read_clipboard:
            try:
                verdict = smoke._verify_installed_checklist(proc, 51, owned)
            except AssertionError:
                verdict = None
        self.assertEqual(actual[0], (smoke._COPY_CHECKLIST, False, ()))
        self.assertEqual(invoked, [7, 8])
        return verdict, read_clipboard.call_count

    def test_explicit_copy_requires_real_menu_acknowledgment_before_clipboard_read(self):
        self.assertEqual(self.run_driver(), ("directory_not_proved", 1))
        self.assertEqual(self.run_driver(result=clipboard.PRIMARY_NOT_PROVED), ("primary_not_proved", 1))
        self.assertEqual(self.run_driver(failure=True), (None, 0))

    def test_distinguishes_limited_positive_absent_and_wrong_result(self):
        self.assertEqual(self.run_driver(result=clipboard.LOCAL_SCOPE_ONLY), ("local_scope_only", 1))
        self.assertEqual(self.run_driver(result=clipboard.UNAVAILABLE), ("clipboard_unavailable", 1))
        self.assertEqual(self.run_driver(result=clipboard.UNEXPECTED), (None, 1))


class HostedClipboardScope(unittest.TestCase):
    def get_clipboard(self, *, owner_pid=123, owner_tid=10, opens=True, payload=None):
        data = payload if payload is not None else b"\0\0"
        keep = ctypes.create_string_buffer(data)
        def identity(hwnd, value):
            ctypes.cast(value, ctypes.POINTER(ctypes.wintypes.DWORD)).contents.value = (
                123 if hwnd == 51 else owner_pid)
            return 10 if hwnd == 51 else owner_tid
        u = SimpleNamespace(GetWindowThreadProcessId=identity, OpenClipboard=Mock(return_value=opens),
                            GetClipboardOwner=Mock(return_value=52), GetClipboardData=Mock(return_value=53),
                            CloseClipboard=Mock())
        k = SimpleNamespace(GlobalSize=Mock(return_value=len(data)),
                            GlobalLock=Mock(return_value=ctypes.addressof(keep)), GlobalUnlock=Mock())
        return clipboard.read_checklist(u, k, 123, 51), u, k

    def test_never_reads_other_process_or_other_ui_thread(self):
        for owner in ({"owner_pid": 456}, {"owner_tid": 11}, {"opens": False}):
            with self.subTest(owner=owner):
                result, u, k = self.get_clipboard(**owner)
                self.assertEqual(result, clipboard.UNAVAILABLE)
                u.GetClipboardData.assert_not_called()
                k.GlobalLock.assert_not_called()
                self.assertEqual(u.CloseClipboard.call_count, int(owner.get("opens", True)))

    def test_copy_checks_full_text_and_bounds_with_no_output(self):
        for text, expected in clipboard._CHECKLISTS.items():
            result, u, k = self.get_clipboard(payload=text.replace("\n", "\r\n").encode("utf-16-le") + b"\0\0")
            self.assertEqual(result, expected)
            self.assertEqual(u.GetClipboardData.call_args_list, [call(13)])
            self.assertEqual(k.GlobalUnlock.call_args_list, [call(53)])
            u.CloseClipboard.assert_called_once()
            for corrupted in (text.encode("utf-16-le"), (text + " synthetic original title\0").encode("utf-16-le"),
                              b"\xff" * (clipboard._MAX_BYTES + 2)):
                with self.subTest(expected=expected, length=len(corrupted)):
                    self.assertEqual(self.get_clipboard(payload=corrupted)[0], clipboard.UNEXPECTED)

    def test_clipboard_cli_does_nothing_on_self_hosted_or_malformed_pid(self):
        for runner, args in (("self-hosted", ["123", "51"]), ("github-hosted", ["different", "51"])):
            with patch.object(clipboard.sys, "platform", "win32"), \
                 patch.dict(os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT=runner), \
                 patch.object(ctypes, "WinDLL", create=True) as dll:
                self.assertEqual(clipboard.main(args), clipboard.UNAVAILABLE)
                dll.assert_not_called()


class ExplicitInstalledPrivateControl(unittest.TestCase):
    def test_provisioning_creates_only_three_named_empty_directories(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            sid = "S-1-5-21-123-456-789-1001"
            create = Mock(side_effect=lambda name, _user: Path(name).mkdir())
            native = SimpleNamespace(create_directory=create)
            profile = smoke._create_empty_private_fixture_profile(native, root, sid)
            vendor = profile / "Dottttt"
            data = vendor / "data"
            self.assertEqual(create.call_args_list, [call(str(path), sid) for path in (profile, vendor, data)])
            self.assertEqual(set(root.rglob("*")), {profile, vendor, data})
            self.assertEqual(list(data.iterdir()), [])
            create.reset_mock()
            with self.assertRaises(AssertionError):
                smoke._create_empty_private_fixture_profile(native, root, sid)
            create.assert_not_called()

    def test_fixed_verdict_never_upgrades_missing_or_mismatched_evidence(self):
        result = smoke._private_fixture_observation
        self.assertIn("local-scope-only", result("local_scope_only", True))
        self.assertIn("did not meet", result("primary_not_proved", False))
        for native in (True, False):
            self.assertIn("no positive verdict", result("clipboard_unavailable", native))
            for wrong in ("directory_not_proved", None,
                          "primary_not_proved" if native else "local_scope_only"):
                with self.subTest(native=native, wrong=wrong), self.assertRaises(AssertionError):
                    result(wrong, native)

    def test_self_hosted_has_no_private_fixture_or_app_launch(self):
        with patch.object(smoke.sys, "platform", "win32"), \
             patch.dict(os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="self-hosted"), \
             patch.object(smoke, "_private_fixture_root") as root, \
             patch.object(smoke, "installed_desktop") as app:
            smoke.exercise_explicit_private_installed_workspace(None, None)
            root.assert_not_called()
            app.assert_not_called()


class InstalledPanelStartupRace(unittest.TestCase):
    def driver(self, receipts, *, retry=True, prerequisite_owner=51,
               prerequisite_class="TkTopLevel", expires=False):
        proc = SimpleNamespace(pid=123, poll=lambda: None)
        state = {"visible": None, "time": 0}
        verified, closed = [], []
        dispatched = []
        help_title, check_title = "手机续聊接入条件", smoke._PHONE_SETUP_PANEL

        def window(pid, title, *, window_class=None):
            self.assertEqual(pid, proc.pid)
            if title == "Dottttt · 个人助手":
                return 51
            row = state["visible"]
            return row[1] if (row and row[0] == title
                             and window_class in (None, row[2])) else None

        def dispatch(actual, *, expected_hwnd=None, deadline=None):
            self.assertIs(actual, proc)
            self.assertIsNone(state["visible"])
            self.assertEqual(expected_hwnd, 51 if dispatched else None)
            self.assertEqual(deadline, None if dispatched else 25)
            dispatched.append(expected_hwnd)
            title = next(receipts)
            state["visible"] = (title, 73 if title == help_title else 74,
                                prerequisite_class if title == help_title else "TkTopLevel")
            return 51

        def close(hwnd, message, wparam, lparam):
            self.assertEqual((message, wparam, lparam), (0x0010, 0, 0))
            self.assertEqual(state["visible"][1], hwnd)
            state["visible"] = None
            closed.append(hwnd)
            if expires:
                state["time"] = 25
            return 1

        def verify(actual, hwnd, owned):
            self.assertIs(actual, proc)
            self.assertEqual(hwnd, 74)
            self.assertEqual(owned(), hwnd)
            verified.append(hwnd)
            return "local_scope_only"

        native = SimpleNamespace(
            GetWindow=Mock(side_effect=lambda hwnd, _flag: prerequisite_owner if hwnd == 73 else 51),
            PostMessageW=Mock(side_effect=close))
        with patch.object(smoke.sys, "platform", "win32"), \
             patch.dict(os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"), \
             patch.object(smoke.time, "monotonic", side_effect=lambda: state["time"]), \
             patch.object(smoke, "window", side_effect=window), \
             patch.object(smoke, "_dispatch_installed_phone_menu", side_effect=dispatch) as enter, \
             patch.object(smoke, "_verify_installed_checklist", side_effect=verify), \
             patch.object(ctypes, "WinDLL", return_value=native, create=True):
            try:
                result = smoke.exercise_installed_phone_panel(proc, selected=True, report=False,
                                                             retry_prerequisite=retry)
            except (AssertionError, RuntimeError):
                result = None
        return result, enter.call_count, closed, verified

    def test_only_passive_prerequisite_reopens_and_check_is_never_repeated(self):
        help_title, check_title = "手机续聊接入条件", smoke._PHONE_SETUP_PANEL
        self.assertEqual(self.driver(iter([help_title, check_title])),
                         ("local_scope_only", 2, [73, 74], [74]))
        self.assertEqual(self.driver(iter([check_title])),
                         ("local_scope_only", 1, [74], [74]))
        self.assertEqual(self.driver(iter([help_title, help_title])),
                         (None, 2, [73], []))

    def test_default_invalid_owner_invalid_class_and_exhausted_budget_do_not_retry(self):
        help_title = "手机续聊接入条件"
        for kw in ({"retry": False}, {"prerequisite_owner": 99}, {"prerequisite_class": "NotTk"}):
            with self.subTest(kw=kw):
                self.assertEqual(self.driver(iter([help_title]), **kw), (None, 1, [], []))
        self.assertEqual(self.driver(iter([help_title]), expires=True), (None, 1, [73], []))
