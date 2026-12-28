"""Headless owner state + actual Tk preview; entirely synthetic, no sockets."""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, current_thread, main_thread
from time import monotonic, sleep
from types import SimpleNamespace
import os
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from weakref import ref

import assistant_desktop as desktop_ui
from assistant_store import AssistantStore
import mobile_desktop_phone_setup_dialog as dialog
from mobile_desktop_phone_setup import DesktopPhoneContext, DesktopPhoneSetupView, DesktopPhoneTLSFiles
import test_mobile_desktop_phone_setup as certificate_test
import windows_launcher as launcher


_A = "1" * 32
_B = "2" * 32
_MODEL_URL = "http://127.0.0.1:11434/v1/chat/completions"
_MODEL = "synthetic-local-model"
_PRIVATE = "/private/fixture-do-not-render.key"
_ROLES = ("certificate", "private_key", "trust_bundle")
_VERIFIED = DesktopPhoneSetupView("validated_local_only", "fixture", "服务没有启动，也没有配对。", "offline_verified")


class SafeOnlyResult:
    view = _VERIFIED

    @property
    def prepared(self):
        raise AssertionError("preview must not retrieve enablement fields")


class PreviewHeadlessTests(unittest.TestCase):
    def setUp(self):
        context = DesktopPhoneContext(object(), "/local/workspace.sqlite", _A, _MODEL, _MODEL_URL)
        self.current = self.target = dialog.DesktopPhoneSetupTarget(context, 12, "当前会话合成名")
        self.picks = []
        self.selection = _PRIVATE
        self.state = dialog.DesktopPhoneSetupPreview(self.target, lambda: self.current, self.pick)

    def pick(self, role):
        self.picks.append(role)
        return self.selection

    def choose_all(self):
        for role in _ROLES:
            self.assertTrue(self.state.pick(role))

    def test_no_automatic_check_and_only_safe_result_is_displayed(self):
        queued = []
        with patch.object(dialog, "_launch", side_effect=queued.append), \
             patch.object(dialog, "check_desktop_phone_setup", return_value=SafeOnlyResult()) as validate:
            self.assertFalse(self.state.can_check)
            self.assertFalse(self.state.begin())
            self.choose_all()
            self.assertTrue(self.state.can_check)
            self.assertNotIn(_PRIVATE, repr(self.state.notice))
            self.assertEqual(self.picks, list(_ROLES))
            validate.assert_not_called()
            self.assertTrue(self.state.begin())
            self.assertFalse(self.state.begin())
            self.assertFalse(self.state.pick("certificate"))
            self.assertTrue(self.state.busy)
            self.state.poll()
            self.assertEqual(self.state.notice, dialog._CHECKING)
            (already_queued,) = queued
            already_queued()
            self.state.poll()
            validate.assert_called_once_with(enabled=True, context=self.target.context, confirmed_thread_id=_A,
                tls_files=DesktopPhoneTLSFiles(_PRIVATE, _PRIVATE, _PRIVATE))
            self.assertEqual(self.state.notice[0], "只完成检查 · 尚未配对")
            self.assertNotIn(_PRIVATE, repr(self.state.notice))

    def test_late_readiness_cannot_be_applied_to_another_selection(self):
        prior = self.target

        def check(**kwargs):
            self.assertEqual(kwargs, dict(enabled=True, context=prior.context, confirmed_thread_id=_A))
            self.current = replace(prior, selection_generation=13)
            return dialog.DesktopPhoneReadiness("local_scope_only", "过时的检查")

        with patch.object(dialog, "_launch", side_effect=lambda fn: fn()), \
             patch.object(dialog, "check_desktop_phone_readiness", side_effect=check) as check_call:
            self.assertTrue(self.state.can_check_readiness)
            self.assertTrue(self.state.begin_readiness())
            self.assertFalse(self.state.begin_readiness())
            self.state.poll()
            self.assertEqual(self.state.notice, dialog._STALE)
            check_call.assert_called_once()
            self.assertFalse(self.state.can_check_readiness)
            self.assertEqual(self.picks, [])

    def test_cancelled_picker_discards_this_choice_only_and_no_automatic_retry(self):
        with patch.object(dialog, "check_desktop_phone_setup", side_effect=AssertionError("no check")):
            self.choose_all()
            self.selection = ""
            self.assertFalse(self.state.pick("private_key"))
            self.assertFalse(self.state.chosen("private_key"))
            self.assertTrue(self.state.chosen("certificate"))
            self.assertFalse(self.state.can_check)
            self.assertEqual(self.state.notice[0], "未选择文件")

    def test_aba_selection_and_close_cancel_queued_worker_before_reads(self):
        for close in (False, True):
            with self.subTest(close=close):
                self.setUp()
                self.choose_all()
                queued = []
                with patch.object(dialog, "_launch", side_effect=queued.append), \
                     patch.object(dialog, "check_desktop_phone_setup") as check:
                    self.assertTrue(self.state.begin())
                    if close:
                        self.state.close()
                    else:
                        self.current = replace(self.target, selection_generation=14)
                        self.state.poll()
                        self.assertTrue(self.state.stale)
                        self.assertEqual(self.state.notice, dialog._STALE)
                    queued[0]()
                    self.state.poll()
                    check.assert_not_called()
                    self.assertFalse(self.state.busy or self.state.can_choose)
                    self.assertTrue(all(not self.state.chosen(role) for role in _ROLES))

    def test_late_picker_and_late_result_are_both_discarded_on_selection_change(self):
        def nested_picker(_role):
            self.current = replace(self.target, context=replace(self.target.context, selected_thread_id=_B),
                                   selection_generation=13)
            return _PRIVATE

        state = dialog.DesktopPhoneSetupPreview(self.target, lambda: self.current, nested_picker)
        self.assertFalse(state.pick("private_key"))
        self.assertFalse(state.chosen("private_key"))
        self.assertTrue(state.stale)
        self.current = self.target
        self.choose_all()

        def checking(**_args):
            self.current = replace(self.target, selection_generation=99)
            return SafeOnlyResult()

        with patch.object(dialog, "_launch", side_effect=lambda fn: fn()), \
             patch.object(dialog, "check_desktop_phone_setup", side_effect=checking):
            self.state.begin()
            self.state.poll()
        self.assertEqual(self.state.notice, dialog._STALE)

    def test_worker_failure_does_not_ask_for_files_on_workspace_check(self):
        for start in (False, True):
            launch = (lambda fn: fn()) if start else RuntimeError(_PRIVATE)
            with self.subTest(start=start), patch.object(dialog, "_launch", side_effect=launch), \
                    patch.object(dialog, "check_desktop_phone_readiness", side_effect=RuntimeError(_PRIVATE)):
                self.assertEqual(self.state.begin_readiness(), start)
                self.state.poll()
                self.assertTrue(self.state.can_check_readiness)
                self.assertIsNone(self.state.copyable_checklist())
                self.assertIn("未能完成检查", self.state.notice)
                for item in (_PRIVATE, "选择本机文件", "证书"):
                    self.assertNotIn(item, self.state.notice[1])
                self.assertEqual(self.picks, [])

    def test_offline_model_error_and_unexpected_exception_are_actionable_and_sanitized(self):
        missing = replace(self.target, context=replace(self.target.context, model=None))
        model_required = dialog.DesktopPhoneSetupPreview(missing, lambda: missing, self.pick)
        self.assertFalse(model_required.can_choose)
        self.assertEqual(model_required.notice, dialog._START)
        self.choose_all()
        with patch.object(dialog, "_launch", side_effect=lambda fn: fn()), \
             patch.object(dialog, "check_desktop_phone_setup", side_effect=ValueError(_PRIVATE)):
            self.state.begin()
            self.state.poll()
        self.assertEqual(self.state.notice, dialog._FAILED)
        self.assertNotIn(_PRIVATE, repr(self.state.notice))

    def test_exact_installed_window_action_reuses_dialog_and_invalidates_on_selection(self):
        installed = object.__new__(launcher.InstalledWindow)
        installed._installed_mobile = None
        installed._phone_setup_context = lambda thread: replace(self.target.context, selected_thread_id=thread)
        installed._phone_setup_dialog = None
        installed._phone_setup_generation = 0
        installed.root = object()
        installed.chat_id = None
        installed.chat_title = SimpleNamespace(get=lambda: "Visible fixture title")
        installed.thread_rows = [{"id":_A}, {"id":_B}]
        installed.status = Mock()

        def render_native(_root, target, current):
            self.assertEqual(target.context.selected_thread_id, installed.chat_id)
            preview = dialog.DesktopPhoneSetupPreview(target, current, lambda _role: "")
            return SimpleNamespace(window=Mock(), preview=preview, refresh_scope=preview.poll, close=preview.close)

        def activate(window, identifier):
            window.chat_id = identifier

        with patch.object(dialog, "DesktopPhoneSetupDialog", side_effect=render_native) as opened,              patch.object(launcher.AssistantWindow, "activate", new=activate),              patch.object(launcher.AssistantWindow, "open_mobile_devices", side_effect=AssertionError("no pairing dialog")):
            with patch.object(dialog, "show_phone_setup_prerequisites") as prerequisites:
                installed.open_mobile_devices()
                prerequisites.assert_called_once_with(installed.root, has_conversations=True)
            installed.status.set.assert_called_once()
            opened.assert_not_called()
            installed.activate(_A)
            installed.open_mobile_devices()
            first = installed._phone_setup_dialog
            installed.open_mobile_devices()
            first.window.lift.assert_called_once()
            self.assertEqual(opened.call_count, 1)
            installed.activate(_B)
            self.assertTrue(first.preview.stale)
            installed.activate(_A)
            self.assertTrue(first.preview.stale)
            installed.open_mobile_devices()
            self.assertTrue(first.preview.closed)
            self.assertEqual(opened.call_count, 2)
            self.assertFalse(installed._phone_setup_dialog.preview.stale)
            installed.close_phone_setup()
            self.assertIsNone(installed._phone_setup_dialog)

    def test_selected_thread_with_unavailable_scope_preserves_selection_until_explicit_retry(self):
        installed = object.__new__(launcher.InstalledWindow)
        installed._installed_mobile = None
        installed._phone_setup_generation = 7
        installed.root = object()
        installed.chat_id = _A
        installed.chat_title = SimpleNamespace(get=lambda: "Visible fixture title")
        installed.thread_rows = [{"id": _A}, {"id": _B}]
        installed.status = Mock()
        good = replace(self.target.context, selected_thread_id=_A)
        wrong = replace(good, selected_thread_id=_B)

        for invalid in (None, RuntimeError(_PRIVATE), wrong):
            with self.subTest(reason=type(invalid).__name__), ExitStack() as stack:
                provider = installed._phone_setup_context = Mock(side_effect=[invalid, good])
                old_preview = installed._phone_setup_dialog = Mock()
                installed.status.reset_mock()
                prerequisites = stack.enter_context(patch.object(dialog, "show_phone_setup_prerequisites"))
                opened = stack.enter_context(patch.object(dialog, "DesktopPhoneSetupDialog"))
                installed.open_mobile_devices()
                provider.assert_called_once_with(_A)
                old_preview.close.assert_called_once_with()
                self.assertIsNone(installed._phone_setup_dialog)
                self.assertEqual(installed.chat_id, _A)
                self.assertEqual(installed._phone_setup_generation, 7)
                installed.status.set.assert_called_once_with(
                    "暂时无法核对本机会话。请稍后再打开手机续聊设置；本次未发起配对。")
                prerequisites.assert_not_called()
                opened.assert_not_called()
                # The next user click rechecks the same selected thread, without reselecting it.
                installed.open_mobile_devices()
                self.assertEqual(provider.call_count, 2)
                opened.assert_called_once()
                self.assertEqual(opened.call_args.args[1].context.selected_thread_id, _A)
                prerequisites.assert_not_called()

    def test_exact_tk_projection_never_renders_credential_input_or_arms_setup(self):
        def variable():
            return SimpleNamespace(set=Mock())

        panel = object.__new__(dialog.DesktopPhoneSetupDialog)
        panel.preview = self.state
        panel._detail, panel._heading = variable(), variable()
        panel._buttons = {role: Mock() for role in _ROLES}
        panel._choices = {role: variable() for role in _ROLES}
        panel._check, panel._readiness, panel._copy_checklist, panel._copy_bar = (Mock() for _ in range(4))
        panel._advanced_panel, panel._advanced_toggle, panel._heading_label = (Mock() for _ in range(3))
        panel._copy_bar.winfo_manager.return_value = ""
        panel._advanced_panel.winfo_manager.return_value = ""
        panel._advanced_visible = False
        panel._workspace_commands = None
        panel._pick("certificate")
        self.assertEqual(self.picks, [], "a collapsed picker must not start native file selection")
        with patch.object(self.state, "begin") as ensure_not_started:
            panel._begin()
            ensure_not_started.assert_not_called()
        panel._toggle_advanced()
        self.assertTrue(panel._advanced_visible)
        self.assertEqual(self.picks, [])
        self.state.pick("private_key")
        panel._render()
        panel._choices["private_key"].set.assert_called_with("已选择")
        panel._check.configure.assert_called_with(state="disabled")
        with patch.object(dialog, "_launch", side_effect=lambda fn: fn()),              patch.object(dialog, "check_desktop_phone_setup", return_value=SafeOnlyResult()):
            self.choose_all()
            panel._begin()
            panel._check.configure.assert_called_with(state="disabled")
            panel.preview.poll()
            panel._render()
        panel._heading.set.assert_called_with("只完成检查 · 尚未配对")
        panel._detail.set.assert_called_with(_VERIFIED.detail)
        exposed = repr(panel._heading.set.mock_calls) + repr(panel._detail.set.mock_calls)
        self.assertNotIn(_PRIVATE, exposed)

    def test_default_main_hands_only_ordinary_native_setup_scopes_to_gui(self):
        with TemporaryDirectory(prefix="dot-native-preview-main-") as folder, \
             patch.dict(os.environ, {"LOCALAPPDATA":folder}), \
             patch.object(launcher.Backend, "start", return_value=29874), \
             patch.object(launcher.Backend, "close"), patch.object(launcher, "run_gui") as run, \
             patch.object(launcher, "run_trusted_mobile_desktop", side_effect=AssertionError("never enable")):
            self.assertEqual(launcher.main(["--port", "29874", "--model", _MODEL]), 0)
            args, kwargs = run.call_args
            self.assertEqual(args, (29874, False))
            self.assertEqual(set(kwargs), {"phone_setup_context", "model_setup"})
            prefs, model_launch = kwargs["model_setup"]
            self.assertIs(type(prefs), launcher.LocalModelPreferences)
            self.assertEqual((model_launch.name, model_launch.source), (_MODEL, "cli"))
            choose = kwargs["phone_setup_context"]
            self.assertIs(type(choose.__self__), launcher.Backend)
            self.assertIsNone(choose.__self__._mobile_loopback)
            self.assertIsNone(choose(_A))  # no running backend in this test


@unittest.skipUnless(certificate_test._OPENSSL and os.name == "posix", "disposable TLS fixture with Tk display")
class NativeSetupPreviewTk(unittest.TestCase):
    pair = classmethod(certificate_test.DesktopPhoneSetupChecks.pair.__func__)

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("a local virtual Tk display is required")
        # Keep disk and validator fixtures alive until every worker exits.
        resources = self.enterContext(ExitStack())
        self._native_refs = [("root", ref(self.root))]
        self._workers = []
        self.addCleanup(self.cleanup_ui)
        resources.enter_context(patch.object(desktop_ui, "threading", SimpleNamespace(Thread=self._thread)))
        resources.enter_context(patch.object(dialog, "Thread", new=self._thread))
        self.root.geometry("960x660")
        home = Path(resources.enter_context(TemporaryDirectory(prefix="dot-native-preview-tk-"))).resolve()
        self.db = home / "workspace.sqlite"
        self.app = resources.enter_context(closing(AssistantStore(self.db)))
        self.thread, self.other = (self.app.new_thread(name) for name in ("预览会话甲", "预览会话乙"))
        type(self).tls = home
        self.backend = launcher.Backend(self.db, 8765, _MODEL, _MODEL_URL)
        self.backend._thread = SimpleNamespace(is_alive=lambda: True)
        self.backend._server = SimpleNamespace(assistant=SimpleNamespace(store=self.app))
        threads = [self.thread, self.other]

        def local_ui_request(path, _body=None):
            # Do not retain the TestCase through api.request in the Tk window.
            if path == "/api/assistant":
                return {"threads": threads, "model_enabled": True}
            return {"messages": []}

        api = SimpleNamespace(port=8765, request=local_ui_request)
        self.window = launcher.InstalledWindow(self.root, api, phone_setup_context=self.backend.phone_setup_context)
        self._native_refs.append(("installed window", ref(self.window)))
        for name in ("connection", "chat_title", "proposal_text", "tracked_text", "proposal_timezone", "status"):
            self._native_refs.append((name, ref(getattr(self.window, name))))
        self.pump(lambda: bool(self.window.chat_id))

    def _thread(self, *args, **kwargs):
        worker = Thread(*args, **kwargs)
        self._workers.append(worker)
        return worker

    def _watch_panel(self, panel):
        self._native_refs.extend((("setup panel", ref(panel)), ("setup toplevel", ref(panel.window)),
                                  ("setup heading", ref(panel._heading)), ("setup detail", ref(panel._detail))))
        self._native_refs.extend(("setup " + role, ref(var)) for role, var in panel._choices.items())

    def cleanup_ui(self):
        self.assertIs(current_thread(), main_thread())
        root, window = self.root, getattr(self, "window", None)
        try:
            if window is not None:
                window.close_phone_setup()
            launcher._clear_owned_timers(root)
            # Jobs use real threads; none may retain the owner when the test
            # destroys Tk. This joins without delaying the UI to mask a race.
            until = monotonic() + 5
            for worker in self._workers:
                worker.join(max(0, until - monotonic()))
            self.assertFalse(any(worker.is_alive() for worker in self._workers), "Tk fixture worker still active")
        finally:
            try:
                root.destroy()
            finally:
                self.root = self.window = root = window = None
                # Tk widget cycles may survive destroy. Collect before the
                # next test can trigger collection on a different thread.
                gc.collect()
        self.assertEqual([name for name, weak in self._native_refs if weak() is not None], [],
                         "native setup references escaped the Tcl owner thread")

    def pump(self, condition, seconds=2):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            self.root.update()
            if condition():
                return
            sleep(.005)
        self.fail("native preview did not reach the expected UI state")

    @contextmanager
    def offline(self):
        with patch("socket.socket", side_effect=AssertionError("no sockets in preview")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("no remote discovery")), \
             patch("sqlite3.connect", side_effect=AssertionError("no second DB")), \
             patch("mobile_first_party_host.open_first_party_mobile_host", side_effect=AssertionError("no listener")), \
             patch.object(launcher, "run_trusted_mobile_desktop", side_effect=AssertionError("no enablement")):
            yield

    def test_devices_menu_reuses_disabled_unavailable_and_blank_selection(self):
        menu = tk.Menu(self.root)
        with patch.object(launcher.sys, "platform", "linux"):
            self.window.add_phone_setup_menu(menu)
        devices = self.root.nametowidget(menu.entrycget(1, "menu"))
        self.assertEqual(devices.entrycget(0, "label"), "手机续聊设置检查")
        self.assertEqual(menu.entrycget(1, "label"), "设备(D)")
        self.assertEqual(int(menu.entrycget(1, "underline")), 3)
        self.assertEqual(devices.index("end"), 0)
        original = self.app.threads()
        with self.offline(), patch("tkinter.filedialog.askopenfilename") as picker, \
             patch.object(dialog, "check_desktop_phone_readiness") as checks, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            self.window.mobile_button.state(["disabled"])
            devices.invoke(0)  # Even before the native menu mirrors the disabled state.
            self.assertIsNone(self.window._phone_setup_dialog)
            devices.tk.call(devices.cget("postcommand"))
            self.assertEqual(devices.entrycget(0, "state"), "disabled")
            self.window.mobile_button.state(["!disabled"])
            devices.tk.call(devices.cget("postcommand"))
            self.assertEqual(devices.entrycget(0, "state"), "normal")
            self.window._phone_setup_context = lambda _id: None
            devices.invoke(0)
            self.assertIsNone(self.window._phone_setup_dialog)
            self.assertIn("本次未发起配对", self.window.status.get())
            self.window.chat_id = None
            devices.invoke(0)
            self.pump(lambda: "phone_prerequisites" in self.root.children)
            self.assertEqual(self.root.children["phone_prerequisites"].title(), "手机续聊接入条件")
            self.assertIsNone(self.window._phone_setup_dialog)
            for action in (picker, checks, pairing):
                action.assert_not_called()
            self.assertEqual(self.app.threads(), original)
        self.window._phone_setup_context = None
        other = tk.Menu(self.root, tearoff=False)
        self.window.add_phone_setup_menu(other)
        self.assertIsNone(other.index("end"))  # No menu for a trusted/outbound or unowned context.

    def test_windows_direct_menu_reuses_button_and_only_opens_blank_prerequisites(self):
        menu = tk.Menu(self.root, tearoff=False)
        with patch.object(launcher.sys, "platform", "win32"):
            self.window.add_phone_setup_menu(menu)
        label = "手机续聊设置检查(D)"
        self.assertEqual(menu.index("end"), 0)
        self.assertEqual(menu.type(0), "command")
        self.assertEqual(menu.entrycget(0, "label"), label)
        self.assertEqual(int(menu.entrycget(0, "underline")), label.index("D"))
        original = self.app.threads()
        self.window.chat_id = None
        with self.offline(), patch("tkinter.filedialog.askopenfilename") as picker, \
             patch.object(dialog, "check_desktop_phone_readiness") as checks, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            self.window.mobile_button.state(["disabled"])
            menu.invoke(0)
            self.assertNotIn("phone_prerequisites", self.root.children)
            menu.tk.call(menu.cget("postcommand"))
            self.assertEqual(menu.entrycget(0, "state"), "disabled")
            self.window.mobile_button.state(["!disabled"])
            menu.tk.call(menu.cget("postcommand"))
            self.assertEqual(menu.entrycget(0, "state"), "normal")
            menu.invoke(0)
            self.pump(lambda: "phone_prerequisites" in self.root.children)
            self.assertEqual(self.root.children["phone_prerequisites"].title(), "手机续聊接入条件")
            self.assertIsNone(self.window._phone_setup_dialog)
            self.assertEqual(self.app.threads(), original)
            for action in (picker, checks, pairing):
                action.assert_not_called()
        self.window._phone_setup_context = None
        other = tk.Menu(self.root, tearoff=False)
        with patch.object(launcher.sys, "platform", "win32"):
            self.window.add_phone_setup_menu(other)
        self.assertIsNone(other.index("end"))

    def test_windows_workspace_menu_reuses_local_actions_and_never_copies_stale_results(self):
        self.window.activate(self.thread["id"])
        original = self.app.threads()
        outcome = dialog.DesktopPhoneReadiness("unavailable", "未能确认本机工作区是否私有",
                                               stopped_before_conversation=True, storage_stage="directory")
        parked = []
        with self.offline(), patch("tkinter.filedialog.askopenfilename") as picker, \
             patch.object(dialog, "check_desktop_phone_readiness", return_value=outcome) as validator, \
             patch.object(dialog, "check_desktop_phone_setup") as certificates, \
             patch.object(dialog, "_launch", side_effect=parked.append), \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            self.root.clipboard_clear()
            self.root.clipboard_append("synthetic untouched")
            with patch.object(dialog, "_native_workspace_menu", return_value=True):
                self.window.mobile_button.invoke()
            panel = self.window._phone_setup_dialog
            self._watch_panel(panel)
            self.pump(panel._readiness.winfo_viewable)
            menu = panel.window.nametowidget(str(panel.window.cget("menu")))
            self.assertEqual(menu.index("end"), 1)
            for index, label, key in ((0, "检查本机工作区(W)", "W"), (1, "复制核对清单(C)", "C")):
                self.assertEqual(menu.type(index), "command")
                self.assertEqual(menu.entrycget(index, "label"), label)
                self.assertEqual(int(menu.entrycget(index, "underline")), label.index(key))

            def states(check, copy):
                self.assertEqual([menu.entrycget(i, "state") for i in (0, 1)], [check, copy])

            states("normal", "disabled")
            menu.invoke(1)
            self.assertEqual(self.root.clipboard_get(), "synthetic untouched")
            validator.assert_not_called()
            menu.invoke(0)
            states("disabled", "disabled")
            menu.invoke(0)
            self.assertEqual(len(parked), 1)
            parked.pop()()
            self.pump(lambda: not panel.preview.busy)
            states("normal", "normal")
            validator.assert_called_once_with(enabled=True, context=self.backend.phone_setup_context(self.thread["id"]),
                                              confirmed_thread_id=self.thread["id"])
            self.assertEqual(self.root.clipboard_get(), "synthetic untouched")
            with patch.object(panel.window, "clipboard_clear", side_effect=tk.TclError):
                menu.invoke(1)
            self.assertEqual(menu.entrycget(1, "label"), "未能复制核对清单(C)")
            self.assertEqual(self.root.clipboard_get(), "synthetic untouched")
            menu.invoke(1)
            self.assertEqual(menu.entrycget(1, "label"), "已复制核对清单(C)")
            copied = self.root.clipboard_get()
            self.assertEqual(copied, panel._detail.get())
            self.assertIn("未能确认是否私有，未检查会话", copied)
            self.assertIn("未能确认数据目录，未检查主数据库。", copied)
            self.assertIn("配对：未启动", copied)
            for private in (str(self.db), self.thread["id"], self.thread["title"], _MODEL, _MODEL_URL):
                self.assertNotIn(private, copied)

            # A second read immediately clears the previous result and
            # cannot apply its own late result after an ABA selection.
            menu.invoke(0)
            states("disabled", "disabled")
            self.assertEqual(menu.entrycget(1, "label"), "复制核对清单(C)")
            menu.invoke(1)
            self.assertEqual(self.root.clipboard_get(), copied)
            self.window.activate(self.other["id"])
            self.window.activate(self.thread["id"])
            parked.pop()()
            states("disabled", "disabled")
            menu.invoke(1)
            self.assertEqual(self.root.clipboard_get(), copied)
            self.assertEqual(panel._heading.get(), "当前会话已变化")
            self.assertEqual(validator.call_count, 1)
            for action in (picker, certificates, pairing):
                action.assert_not_called()
            self.assertEqual(self.app.threads(), original)

    def test_x11_large_type_menu_reached_from_composer_without_opening_a_connection(self):
        if self.root.tk.call("tk", "windowingsystem") != "x11":
            self.skipTest("event_generate drives X11 Tk menus, not native Win32/Aqua menu loops")
        from tkinter import font
        # Ordinary narrow desktop with accessibility-size text, not a hidden
        # button or direct invocation. The production command sits in a menu.
        self.root.geometry("700x900")
        font.nametofont("TkDefaultFont", root=self.root).configure(size=48)
        menu = tk.Menu(self.root)
        self.window.add_phone_setup_menu(menu)
        self.root.configure(menu=menu)
        self.pump(self.window.compose.winfo_viewable)
        self.root.update()
        self.assertFalse(self.window.mobile_button.winfo_viewable())
        devices = self.root.nametowidget(menu.entrycget(1, "menu"))
        self.window.compose.focus_force()  # Activate the app; never focus a menu/panel for the test.
        self.pump(lambda: self.root.focus_get() is self.window.compose)
        with self.offline(), patch("tkinter.filedialog.askopenfilename") as picker, \
             patch.object(dialog, "check_desktop_phone_readiness") as checks, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            self.window.compose.event_generate("<Alt-KeyPress-d>", when="tail")
            self.pump(lambda: self.root.tk.call("focus") != str(self.window.compose))
            # X11 posts a native Tk menubar clone, not the source Menu widget.
            focus = self.root.tk.call("focus")
            self.assertEqual(self.root.tk.call("winfo", "class", focus), "Menu")
            self.assertEqual(str(self.root.tk.call(focus, "entrycget", "active", "-label")),
                             devices.entrycget(0, "label"))
            self.assertIsNone(self.window._phone_setup_dialog)
            self.root.tk.call("event", "generate", focus, "<KeyPress-Return>", "-when", "tail")
            self.pump(lambda: self.window._phone_setup_dialog is not None and
                      self.window._phone_setup_dialog.window.winfo_viewable())
            panel = self.window._phone_setup_dialog
            self._watch_panel(panel)
            self.assertEqual(panel._heading.get(), "手机尚未连接")
            self.pump(lambda: self.root.focus_get() is panel._readiness)
            self.assertFalse(panel._advanced_panel.winfo_manager())
            self.assertEqual(self.window.compose.get("1.0", "end-1c"), "")
            for action in (picker, checks, pairing):
                action.assert_not_called()
            self.window.activate(self.other["id"])
            self.assertTrue(panel._readiness.instate(["disabled"]))
            self.assertEqual(panel._heading.get(), "当前会话已变化")
            self.assertIsNone(self.window._mobile_dialog)

    def test_existing_button_opens_previews_checks_disposable_cert_and_does_not_pair(self):
        self.cert, self.key = self.pair("disposable", "IP:127.0.0.1")
        self.window.activate(self.thread["id"])
        expected = self.backend.phone_setup_context(self.thread["id"])
        self.assertIs(expected.assistant, self.app)
        self.assertEqual(self.window.mobile_button.cget("text"), "手机续聊设置检查")
        with self.offline(), patch("tkinter.filedialog.askopenfilename",
            side_effect=[str(self.cert), str(self.key), str(self.cert)]) as pick:
            self.window.mobile_button.invoke()
            panel = self.window._phone_setup_dialog
            self._watch_panel(panel)
            self.assertIsNone(self.window._mobile_dialog)
            self.assertEqual(panel._heading.get(), "手机尚未连接")
            self.assertIn("无需准备证书或模型", panel._intro.cget("text"))
            self.assertFalse(panel._advanced_panel.winfo_manager())
            self.assertFalse(panel._check.winfo_viewable())
            self.assertIn("disabled", panel._check.state())
            panel._advanced_toggle.invoke()
            self.pump(panel._check.winfo_viewable)
            pick.assert_not_called()
            for role in _ROLES:
                panel._buttons[role].invoke()
                self.assertEqual(panel._choices[role].get(), "已选择")
            self.assertNotIn("disabled", panel._check.state())
            panel._check.invoke()
            self.pump(lambda: panel._heading.get() == "只完成检查 · 尚未配对")
            self.assertIn("服务尚未启动", panel._detail.get())
            self.assertNotIn(self.key.name, panel._detail.get())
            self.assertNotIn(str(self.db), panel._detail.get())
            self.assertFalse(panel._check.winfo_reqwidth() <= 30)
            self.assertEqual(pick.call_count, 3)
            self.window.activate(self.other["id"])
            self.assertEqual(panel._heading.get(), "当前会话已变化")
            self.assertIn("disabled", panel._check.state())
            self.window.activate(self.thread["id"])
            self.assertEqual(panel._heading.get(), "当前会话已变化")
            self.window.close_phone_setup()
            self.assertFalse(panel.window.winfo_exists())
            self.assertTrue(panel.preview.closed)
            self.assertTrue(all(not panel.preview.chosen(r) for r in _ROLES))
        self.assertEqual(list(self.db.parent.glob(".dot-mobile-*")), [])

    def test_check_real_phone_from_installed_setup_without_cert_or_model_and_never_arms_pairing(self):
        # Scaling can persist for another Tk interpreter on the same X
        # display. Restore before cleanup_ui destroys this root, even if the
        # ordinary assertions below fail. A separate native Word witness
        # intentionally exercises a root constructed at 120 DPI.
        def display_metrics():
            root = self.root
            return (float(root.tk.call("tk", "scaling")),
                    root.winfo_screenwidth(), root.winfo_screenmmwidth(),
                    root.winfo_screenheight(), root.winfo_screenmmheight())

        before = display_metrics()

        def restore_display():
            self.root.tk.call("tk", "scaling", before[0])
            self.assertEqual(display_metrics(), before)

        if self.root.tk.call("tk", "windowingsystem") == "x11":
            self.addCleanup(restore_display)
        self.root.tk.call("tk", "scaling", 120 / 72)
        ctx = self.backend.phone_setup_context
        self.window._phone_setup_context = lambda tid: replace(ctx(tid), model=None)
        self.window.activate(self.thread["id"])
        with self.offline(), patch("tkinter.filedialog.askopenfilename") as pick, \
             patch.object(dialog, "check_desktop_phone_setup") as tls, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            self.window.mobile_button.invoke()
            panel = self.window._phone_setup_dialog
            self._watch_panel(panel)
            self.assertIn("disabled", panel._check.state())
            self.assertTrue(panel._readiness.instate(["!disabled"]))
            panel._readiness.invoke()
            self.pump(lambda: "尚不能连接手机" in panel._heading.get())
            for explanation in ("未启动", "Windows 安装版", "手机上传三份文件：尚不可用", "桌面仍可处理"):
                self.assertIn(explanation, panel._detail.get())
            width, height = panel.window.minsize()
            panel.window.geometry(f"{width}x{height}")
            self.root.update()
            for control in (panel._readiness, panel._back, panel._advanced_toggle):
                self.assertTrue(control.winfo_viewable())
                self.assertGreaterEqual(control.winfo_height(), control.winfo_reqheight())
                self.assertLessEqual(control.winfo_rooty() + control.winfo_height(),
                                     panel.window.winfo_rooty() + panel.window.winfo_height())
            # The toolbar remains accessible when content wraps. The entire
            # three-line verdict must also be scrollable into the viewport.
            scroll = panel._scroll
            scroll.focus_force()
            scroll.yview_moveto(0)
            self.root.update()
            scroll.event_generate("<KeyPress-End>")
            self.root.update()
            self.assertEqual(scroll.yview()[1], 1.0)
            verdict = panel._detail_label
            self.assertGreaterEqual(verdict.winfo_rooty(), scroll.winfo_rooty())
            self.assertLessEqual(verdict.winfo_rooty() + verdict.winfo_height(),
                                 scroll.winfo_rooty() + scroll.winfo_height())
            self.assertIsNone(self.window._mobile_dialog)
            self.assertTrue(all(not panel.preview.chosen(r) for r in _ROLES))
            for tool in (pick, tls, pairing):
                tool.assert_not_called()
            self.window.activate(self.other["id"])
            self.assertEqual(panel._heading.get(), "当前会话已变化")
            self.assertIn("disabled", panel._readiness.state())
            self.window.close_phone_setup()

    def test_workspace_action_does_not_promise_live_phone_or_model_across_owner_statuses(self):
        ctx = self.backend.phone_setup_context
        for configured, state, verdict in (
            (False, "unavailable", "未能核对当前会话和私有工作区"),
            (True, "local_scope_only", "已核对当前会话和工作区，尚不能连接手机"),
        ):
            with self.subTest(configured=configured):
                self.window._phone_setup_context = (
                    lambda tid, active=configured: ctx(tid) if active else replace(ctx(tid), model=None))
                self.window.activate(self.thread["id"])
                local_outcome = dialog.DesktopPhoneReadiness(state, verdict)
                with self.offline(), patch("tkinter.filedialog.askopenfilename") as pick, \
                     patch.object(dialog, "check_desktop_phone_readiness", return_value=local_outcome) as inspect, \
                     patch.object(dialog, "check_desktop_phone_setup") as certificates, \
                     patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
                    self.root.clipboard_clear()
                    self.root.clipboard_append("synthetic clipboard marker")
                    self.window.mobile_button.invoke()
                    panel = self.window._phone_setup_dialog
                    self._watch_panel(panel)
                    self.pump(panel._readiness.winfo_viewable)
                    self.assertEqual(panel._readiness.cget("text"), "检查本机工作区")
                    self.assertFalse(panel.preview.can_check)
                    self.assertEqual(panel.preview.can_choose, configured)
                    self.assertIn("无需准备证书或模型", panel._intro.cget("text"))
                    self.assertEqual(panel._heading.get(), "手机尚未连接")
                    self.assertFalse(panel._check.winfo_viewable())
                    advanced = panel._advanced_toggle
                    advanced.focus_force()
                    self.root.update()
                    advanced.event_generate("<KeyPress-space>", when="tail")
                    advanced.event_generate("<KeyRelease-space>", when="tail")
                    self.pump(panel._check.winfo_viewable)
                    self.assertEqual(panel._buttons["certificate"].instate(["!disabled"]), configured)
                    self.assertTrue(panel._check.instate(["disabled"]))
                    advanced.event_generate("<KeyPress-space>", when="tail")
                    advanced.event_generate("<KeyRelease-space>", when="tail")
                    self.pump(lambda: not panel._check.winfo_viewable())
                    for operation in (pick, inspect, certificates, pairing):
                        operation.assert_not_called()
                    self.assertEqual(self.root.clipboard_get(), "synthetic clipboard marker")
                    action = panel._readiness
                    action.focus_force()
                    self.root.update()
                    self.assertIs(panel.window.focus_get(), action)
                    action.event_generate("<KeyPress-space>", when="tail")
                    action.event_generate("<KeyRelease-space>", when="tail")
                    self.pump(lambda: panel._heading.get() == verdict)
                    (call,) = inspect.call_args_list
                    self.assertEqual(call.kwargs["context"].model, _MODEL if configured else None)
                    self.assertEqual(call.kwargs["confirmed_thread_id"], self.thread["id"])
                    self.assertIn("配对：未启动", panel._detail.get())
                    self.assertIn("证书检查通过也不能连接", panel._detail.get())
                    self.assertIn("手机上传三份文件：尚不可用", panel._detail.get())
                    self.assertIsNone(self.window._mobile_dialog)
                    self.assertFalse(any(panel.preview.chosen(r) for r in _ROLES))
                    self.assertEqual(self.root.clipboard_get(), "synthetic clipboard marker")
                    self.assertIn("本机核对清单", panel._detail.get())
                    self.assertIn("本机工作区：已核对" if configured else "本机工作区：未能核对", panel._detail.get())
                    self.assertIn("已配置，未验证可用性" if configured else "本机模型：未配置", panel._detail.get())
                    self.assertIn("下一步：", panel._detail.get())

                    copy = panel._copy_checklist
                    self.pump(copy.winfo_viewable)
                    copy.focus_force()
                    self.root.update()
                    self.assertIs(panel.window.focus_get(), copy)
                    self.assertEqual(self.root.clipboard_get(), "synthetic clipboard marker")
                    copy.event_generate("<KeyPress-space>", when="tail")
                    copy.event_generate("<KeyRelease-space>", when="tail")
                    self.pump(lambda: self.root.clipboard_get().startswith("本机核对清单"))
                    copied = self.root.clipboard_get()
                    self.assertEqual(copied, panel._detail.get())
                    for secret in (str(self.db), self.thread["id"], self.thread["title"], _MODEL, _MODEL_URL):
                        self.assertNotIn(secret, copied)

                    # Revoking selection invalidates prior local readiness
                    # even if the owner navigates back to the same title.
                    self.window.activate(self.other["id"])
                    self.window.activate(self.thread["id"])
                    self.assertEqual(panel._heading.get(), "当前会话已变化")
                    self.assertTrue(action.instate(["disabled"]))
                    self.assertNotIn(verdict, panel._detail.get())
                    self.assertFalse(copy.winfo_viewable())
                    self.assertFalse(panel._copy_readiness())
                    self.assertEqual(self.root.clipboard_get(), copied)
                    for operation in (pick, certificates, pairing):
                        operation.assert_not_called()
                    panel.window.focus_force()
                    self.root.update()
                    panel.window.event_generate("<Escape>", when="tail")
                    self.pump(lambda: not panel.window.winfo_exists())
                    self.assertTrue(panel.preview.closed)
                    self.window.close_phone_setup()

    def test_blank_first_run_explains_phone_prerequisites_without_creating_chat(self):
        original = self.app.threads()
        self.window.chat_id = None
        self.window.thread_rows = []
        root, widget = self.root, self.window.mobile_button
        # This case exercises the visible button; narrow layouts use the device-menu test.
        root.geometry("1280x760")
        self.pump(widget.winfo_viewable)
        native_calls = []

        def block_native(*_args, **_kwargs):
            # A regression must fail, not strand CI inside NSAlert/MessageBox.
            native_calls.append("unexpected native modal")
            return "ok"

        with self.offline(), patch("tkinter.filedialog.askopenfilename") as pick, \
             patch.object(dialog, "check_desktop_phone_readiness") as inspect, \
             patch.object(dialog, "check_desktop_phone_setup") as cert, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing, \
             patch("tkinter.messagebox.showinfo", new=block_native), \
             patch.object(tk.Misc, "clipboard_clear") as clear, \
             patch.object(tk.Misc, "clipboard_append") as append:
            for key in ("<Return>", "<Escape>", "WM_DELETE_WINDOW"):
                widget.focus_force()  # simulate activating the app, not the dialog
                self.pump(lambda: root.focus_get() is widget)
                widget.invoke()
                self.assertFalse(native_calls)
                win = root.children["phone_prerequisites"]
                try:
                    done = win.children["done"]
                    self.pump(lambda: done.winfo_viewable() and root.focus_get() is done)
                    self.assertIs(root.grab_current(), win)
                    self.assertEqual(win.grab_status(), "local")
                    self.assertEqual(win.title(), "手机续聊接入条件")
                    self.assertEqual([w for w in win.winfo_children() if w.winfo_class() == "TButton"], [done])
                    self.assertEqual(str(done.cget("default")), "active")
                    self.assertEqual(done.cget("text"), "知道了")
                    self.assertTrue(done.instate(["!disabled"]))
                    labels = [w for w in win.winfo_children() if w.winfo_class() == "TLabel"]
                    self.assertTrue(all(w.winfo_viewable() for w in labels))
                    visible = "\n".join(w.cget("text") for w in labels)
                    for expected in ("安装版尚不能配对或连接真机", "新建会话", "检查本机工作区",
                                     "不需要证书或本机模型", "不会开通手机续聊", "撤回会话"):
                        self.assertIn(expected, visible)
                    widget.invoke()
                    self.assertIs(root.children["phone_prerequisites"], win)
                    if key == "WM_DELETE_WINDOW":
                        win.tk.call(win.protocol(key))
                    else:
                        done.event_generate(key, when="tail")
                    self.pump(lambda: not win.winfo_exists() and root.focus_get() is widget)
                    self.assertIsNone(root.grab_current())
                finally:
                    if win.winfo_exists():
                        win.destroy()  # only this fixture's own top-level
            self.assertIsNone(self.window._phone_setup_dialog)
            self.assertIsNone(self.window._mobile_dialog)
            for action in (pick, inspect, cert, pairing, clear, append):
                action.assert_not_called()
        self.assertEqual(self.app.threads(), original)
        self.assertEqual(list(self.db.parent.glob(".dot-mobile-*")), [])

    def test_prerequisites_respect_another_dialog_and_existing_threads(self):
        root = self.root
        other = tk.Toplevel(root)
        try:
            self.pump(other.winfo_viewable)
            other.grab_set()
            with patch("tkinter.messagebox.showinfo", return_value="ok") as native:
                dialog.show_phone_setup_prerequisites(root, has_conversations=True)
                native.assert_not_called()
            self.assertNotIn("phone_prerequisites", root.children)
            self.assertIs(root.grab_current(), other)
        finally:
            other.destroy()
        dialog.show_phone_setup_prerequisites(root, has_conversations=True)
        win = root.children["phone_prerequisites"]
        try:
            self.pump(win.winfo_viewable)
            instructions = win.children["instructions"].cget("text")
            self.assertIn("请选择一条已有的本机会话", instructions)
            self.assertNotIn("新建会话", instructions)
            win.children["done"].invoke()
            self.assertFalse(win.winfo_exists())
        finally:
            if win.winfo_exists():
                win.destroy()

    def test_no_selected_thread_or_cancelled_picker_never_validates(self):
        with self.offline(), patch("tkinter.filedialog.askopenfilename", side_effect=[""]) as pick, \
             patch.object(dialog, "check_desktop_phone_setup", side_effect=AssertionError("not asked")):
            self.window.chat_id = None
            with patch.object(dialog, "show_phone_setup_prerequisites") as prerequisites:
                self.window.mobile_button.invoke()
                prerequisites.assert_called_once_with(self.root, has_conversations=True)
            self.assertIsNone(self.window._phone_setup_dialog)
            self.assertIn("先选定一个已有会话", self.window.status.get())
            pick.assert_not_called()
            self.window.activate(self.other["id"])
            self.window.mobile_button.invoke()
            panel = self.window._phone_setup_dialog
            self._watch_panel(panel)
            panel._advanced_toggle.invoke()
            panel._buttons["private_key"].invoke()
            self.assertEqual(panel._heading.get(), "未选择文件")
            self.assertEqual(panel._choices["private_key"].get(), "未选择")
            self.assertIn("disabled", panel._check.state())
            self.window.close_phone_setup()


if __name__ == "__main__":
    unittest.main()
