"""Actual Linux desktop enroll/SEND consent; probe readiness, never send text."""
import gc
import json
import tkinter as tk
from unittest.mock import patch
from weakref import ref
import unittest

from mobile_enrolled_conversation_scope import EnrolledConversationGrant
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER
from mobile_enrolled_text import EnrolledTextPermission, REPLY_ROUTE, TEXT_HEADER, open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
import test_mobile_enrolled_text as text_fixture
import test_mobile_native_enrolled_desktop as desktop_fixture


class NativeEnrolledSendTests(desktop_fixture.EnrolledDesktopPilotNative):
    def setUp(self):
        # Close the owned service first, then let Tk's main thread collect
        # any detached widgets before the next fixture starts another worker.
        self.addCleanup(gc.collect)
        super().setUp()

    def attach_send(self, root):
        # A locally opted-in provider object is part of the real contract.
        # Do not start a model or allow any provider request in these tests.
        provider = LoopbackMobileTextProvider("synthetic-unused", 34391, enabled=True)
        self.model = self.enterContext(patch.object(provider, "_call", side_effect=AssertionError("no model")))
        self.channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=self.owner,
                                                  local_model=provider)
        self.assertIsNotNone(self.channel)
        self.addCleanup(self.channel.close)
        return open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                          owner=self.owner, send_channel=self.channel)

    def share_from_main_window(self, root, app):
        self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
        self.select_thread(app, self.selected["id"])
        # The genuine selection also issues local history/attachment reads.
        # Let that work finish before asking the fail-closed native owner.
        self.pump(root, lambda: not app.active)
        app.mobile_button.invoke()
        review = app._outbound_ui._review
        self.assertIsNotNone(review, app.status.get())
        review._approve.invoke()
        scope = app._outbound_ui._grant
        self.assertIs(type(scope), EnrolledConversationGrant)
        return scope

    def status_probe(self, cookie):
        # The existing authenticated readiness-only branch. No SEND route and
        # no public selector is forwarded into the native GUI.
        return text_fixture.EnrolledTextKernel.boot(self, cookie, path=REPLY_ROUTE,
              **{ENROLLED_BOOTSTRAP_HEADER: None, TEXT_HEADER: "v1"})

    def assert_send_ready(self, cookie):
        headers, _, body = self.status_probe(cookie).partition(b"\r\n\r\n")
        self.assertTrue(headers.startswith(b"HTTP/1.1 200 OK"))
        observed = json.loads(body)
        self.assertEqual(set(observed), {"state", "expires_at", "grant"})
        self.assertEqual(observed["state"], "send_ready")

    def test_send_cancel_then_explicit_allow_revoke_and_reuse_same_boot_grant(self):
        root = self.make_root()
        app = None
        try:
            app = self.attach_send(root)
            panel = app._outbound_ui._send
            self.assertFalse(panel.frame.winfo_ismapped())
            self.assertIsNone(self.channel._permission)
            cookie = self.confirm()
            scope = self.share_from_main_window(root, app)
            root.update()
            self.assertTrue(panel._allow.winfo_viewable())
            self.assertEqual(panel._allow.cget("text"), "允许从手机发一条新消息")
            self.assertEqual(self.channel.snapshot(scope), "off")
            self.assertEqual(self.status_probe(cookie), b"")
            self.status(cookie, scope)

            asked = []

            def decline(title, text, *, parent, default):
                asked.append((title, text, parent is root, default))
                return False

            with patch("tkinter.messagebox.askyesno", decline):
                panel._allow.invoke()
            (_, text, native_parent, default), = asked
            self.assertTrue(native_parent)
            self.assertEqual(default, "no")
            for phrase in ("不会共享旧消息", "发一条新文字", "对应的回复", "不会调用工具"):
                self.assertIn(phrase, text)
            self.assertIs(self.owner._grant, scope)
            self.assertIsNone(self.channel._permission)
            self.assertEqual(self.status_probe(cookie), b"")
            self.assertEqual(self.channel.snapshot(scope), "off")
            self.assertTrue(panel._allow.instate(["!disabled"]))

            with patch("tkinter.messagebox.askyesno", lambda *_args, **_kwargs: True):
                panel._allow.invoke()
            permit = self.channel._permission
            self.assertIs(type(permit), EnrolledTextPermission)
            self.assertIs(permit.scope, scope)
            self.assertIs(app._outbound_ui._grant, scope)
            self.assertEqual(self.channel.snapshot(scope), "available")
            self.assert_send_ready(cookie)
            self.assertNotIn(permit.selector, panel._status.get())
            self.assertIn("不代表手机已发送", panel._status.get())
            self.assertTrue(panel._allow.instate(["disabled"]))
            self.assertTrue(panel._revoke.instate(["!disabled"]))
            # Render the separately defined admitted-state safely; this
            # presentation-only probe does not send a handset message.
            with patch.object(self.channel, "snapshot", return_value="used"):
                panel.sync(scope)
                self.assertIn("不代表回复已经完成", panel._status.get())
                self.assertTrue(panel._allow.instate(["disabled"]))

            panel._revoke.invoke()
            self.assertEqual(self.channel.snapshot(scope), "off")
            self.assertIsNone(self.channel._permission)
            self.assertEqual(self.status_probe(cookie), b"")
            self.assertIn("发送许可未开启", panel._status.get())
            self.assertTrue(panel._allow.instate(["!disabled"]))
            self.status(cookie, scope)  # Revoke SEND only, without reopening BOOT.

            with patch("tkinter.messagebox.askyesno", lambda *_args, **_kwargs: True):
                panel._allow.invoke()
            self.assertIsNot(self.channel._permission, permit)
            self.assertIs(self.channel._permission.scope, scope)
            self.assertIs(self.owner._grant, scope)
            self.assert_send_ready(cookie)
            root.withdraw()
            self.pump(root, lambda: self.owner._grant is None)
            self.assertIsNone(self.channel._permission)
            self.assertEqual(self.status_probe(cookie), b"")
            self.assertEqual(self.boot(cookie), b"")
            self.model.assert_not_called()
            self.assertEqual([m["text"] for m in self.assistant.history(scope.thread)],
                             ["Existing original text stays on the desktop."])
        finally:
            self.clean(root, app)

    def test_real_x11_confirmation_default_enter_and_window_close_do_not_allow(self):
        root = self.make_root()
        app = None
        try:
            if root.tk.call("tk", "windowingsystem") != "x11":
                self.skipTest("Tcl's X11 dialog is required for the focus check")
            app = self.attach_send(root)
            cookie = self.confirm()
            scope = self.share_from_main_window(root, app)
            panel = app._outbound_ui._send
            widget = ".__tk__messagebox"  # Tk's system confirmation, not a test dialog.
            observations = []

            def interact(action, retries=0):
                exists = root.tk.getboolean(root.tk.call("winfo", "exists", widget))
                if not exists or not root.tk.getboolean(root.tk.call("winfo", "viewable", widget)):
                    if retries < 80:
                        root.after(15, driver(), action, retries + 1)
                    return
                if action == "enter":
                    focus = str(root.tk.call("focus"))
                    if not focus.startswith(widget + ".") and retries < 80:
                        root.after(15, driver(), action, retries + 1)
                        return
                    observations.append(focus)
                    if focus.startswith(widget + "."):
                        root.tk.call("event", "generate", focus, "<Return>")
                        return
                else:
                    observations.append("closed")
                root.tk.eval(root.tk.call("wm", "protocol", widget, "WM_DELETE_WINDOW"))

            driver = ref(interact)  # Do not leave a callback cycle retaining Tk.
            for action in ("enter", "close"):
                root.after(20, interact, action)
                panel._allow.invoke()
                self.assertEqual(self.channel.snapshot(scope), "off")
                self.assertEqual(self.status_probe(cookie), b"")
            self.assertEqual(observations, [widget + ".no", "closed"])
            self.status(cookie, scope)
            self.model.assert_not_called()
        except tk.TclError as exc:
            self.fail(f"native X11 confirmation failed: {type(exc).__name__}")
        finally:
            self.clean(root, app)

    def test_switch_during_send_prompt_does_not_allow_against_returned_view(self):
        root = self.make_root()
        app = None
        try:
            app = self.attach_send(root)
            cookie = self.confirm()
            scope = self.share_from_main_window(root, app)
            panel = app._outbound_ui._send

            def stale_answer(*args, **kwargs):
                self.select_thread(app, self.other["id"])
                self.select_thread(app, self.selected["id"])
                return True

            with (patch("tkinter.messagebox.askyesno", stale_answer),
                  patch.object(self.channel, "allow_send", wraps=self.channel.allow_send) as allow):
                panel._allow.invoke()
                allow.assert_not_called()
            self.assertIsNone(self.channel._permission)
            self.assertIsNone(self.owner._grant)
            self.assertEqual(self.channel.snapshot(scope), "unavailable")
            self.assertEqual(self.status_probe(cookie), b"")
            self.assertFalse(panel.frame.winfo_ismapped())
            self.model.assert_not_called()
        finally:
            self.clean(root, app)

    def test_bad_channel_is_not_accepted_as_native_owner(self):
        root = self.make_root()
        try:
            with self.assertRaisesRegex(ValueError, "待用文本通道"):
                open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                            owner=self.owner, send_channel=object())
            self.assertEqual(root.winfo_children(), [])
        finally:
            self.clean(root, None)


def load_tests(loader, tests, pattern):
    # Inherit the exact owner's setup and native launcher helpers, not its
    # separate BOOT/desktop assertion cases (their module runs independently).
    return unittest.TestSuite(NativeEnrolledSendTests(name)
                              for name in NativeEnrolledSendTests.__dict__ if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
