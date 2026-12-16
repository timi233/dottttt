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

    def test_offline_model_error_and_unexpected_exception_are_actionable_and_sanitized(self):
        missing = replace(self.target, context=replace(self.target.context, model=None))
        model_required = dialog.DesktopPhoneSetupPreview(missing, lambda: missing, self.pick)
        self.assertFalse(model_required.can_choose)
        self.assertEqual(model_required.notice[0], "需要现有的本机模型")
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

    def test_exact_tk_projection_never_renders_credential_input_or_arms_setup(self):
        def variable():
            return SimpleNamespace(set=Mock())

        panel = object.__new__(dialog.DesktopPhoneSetupDialog)
        panel.preview = self.state
        panel._detail, panel._heading = variable(), variable()
        panel._buttons = {role: Mock() for role in _ROLES}
        panel._choices = {role: variable() for role in _ROLES}
        panel._check, panel._readiness, panel._copy_checklist, panel._copy_bar = (Mock() for _ in range(4))
        panel._copy_bar.winfo_manager.return_value = ""
        self.state.pick("private_key")
        panel._render()
        panel._choices["private_key"].set.assert_called_once_with("已选择")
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
            self.assertEqual(panel._heading.get(), "尚未检查")
            self.assertIn("disabled", panel._check.state())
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
            for control in (panel._readiness, panel._check):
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
                    self.assertIn("模型", panel._detail.get())
                    self.assertIn("未验证" if configured else "不会验证", panel._detail.get())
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
        self.window.thread_rows = []  # first-run view with no available conversation
        result, timers = [], []
        root, widget = self.root, self.window.mobile_button
        self.pump(widget.winfo_viewable)
        widget.focus_force()  # owner activates the real keyboard-focused action
        self.pump(lambda: root.focus_get() is widget)

        def children(path):
            # Do not create a recursive closure cycle which can retain Tk
            # until a subsequent test's worker runs cyclic GC.
            pending = list(root.tk.splitlist(root.tk.call("winfo", "children", path)))
            while pending:
                child = pending.pop()
                yield child
                pending.extend(root.tk.splitlist(root.tk.call("winfo", "children", child)))

        def observe_modal():
            matches = [w for w in children(".") if root.tk.call("winfo", "toplevel", w) == w
                       and root.tk.call("wm", "title", w) == "手机续聊接入条件"]
            if not matches:
                result.append(("missing", False))
                return
            win, = matches
            labels = [str(root.tk.call(w, "cget", "-text")) for w in children(win)
                      if root.tk.call("winfo", "class", w) in ("Label", "TLabel")]
            buttons = [w for w in children(win) if root.tk.call("winfo", "class", w) in ("Button", "TButton")]
            focus = str(root.tk.call("focus"))
            focused = focus in buttons
            result.append(("\n".join(labels), focused))

            def dismiss_if_regressed():
                if str(root.tk.call("winfo", "exists", win)) == "1":
                    result.append(("keyboard_not_dismissed", False))
                    root.tk.call(buttons[0], "invoke")

            timers.append(root.after(150, dismiss_if_regressed))
            # The built-in native modal owns its focused default button.
            if focused:
                root.tk.call("event", "generate", focus, "<KeyPress-Return>", "-when", "tail")

        with self.offline(), patch("tkinter.filedialog.askopenfilename") as pick, \
             patch.object(dialog, "check_desktop_phone_readiness") as inspect, \
             patch.object(dialog, "check_desktop_phone_setup") as cert, \
             patch("mobile_pairing_dialog.MobilePairingDialog") as pairing:
            timers.append(root.after(100, observe_modal))
            try:
                widget.invoke()
            finally:
                for timer in timers:
                    root.after_cancel(timer)
                timers.clear()
            self.assertTrue(result, "no visible prerequisite help for a blank first run")
            self.assertEqual(len(result), 1)
            visible, focused = result[0]
            self.assertTrue(focused)
            for expected in ("安装版尚不能配对或连接真机", "新建会话", "检查本机工作区",
                             "不需要证书或本机模型", "不会开通手机续聊"):
                self.assertIn(expected, visible)
            self.assertIsNone(self.window._phone_setup_dialog)
            self.assertIsNone(self.window._mobile_dialog)
            for action in (pick, inspect, cert, pairing):
                action.assert_not_called()
        self.assertEqual(self.app.threads(), original)
        self.assertEqual(list(self.db.parent.glob(".dot-mobile-*")), [])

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
            panel._buttons["private_key"].invoke()
            self.assertEqual(panel._heading.get(), "未选择文件")
            self.assertEqual(panel._choices["private_key"].get(), "未选择")
            self.assertIn("disabled", panel._check.state())
            self.window.close_phone_setup()


if __name__ == "__main__":
    unittest.main()
