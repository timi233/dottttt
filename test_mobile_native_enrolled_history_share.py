"""Actual source pilot Tk/mTLS/SQLite; explicit direct-only history grant."""
import json
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_store import OFFLINE
from mobile_enrolled_conversation_scope import EnrolledHistoryGrant
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
import test_mobile_native_enrolled_history_preview as fixture
import test_mobile_enrolled_text as text_fixture

BOOT = "/api/mobile/enrolled/history/bootstrap"
READ = "/api/mobile/enrolled/history/read"
BH, RH = "x-dot-enrolled-history-bootstrap", "x-dot-enrolled-history-proof"


class NativeDirectHistory(fixture.NativeLocalHistoryPreview):
    boot = text_fixture.EnrolledTextKernel.boot
    def start(self):
        self.listener_handle = self.open_listener(history_confirmed=True)
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def attach(self, root, *, enabled=True):
        return open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                          owner=self.owner, share_history=enabled)

    def history_boot(self, cookie, **overrides):
        return self.boot(cookie, path=BOOT, **{ENROLLED_BOOTSTRAP_HEADER: None, BH: "v1", **overrides})

    def history_read(self, cookie, proof, **overrides):
        return self.boot(cookie, path=READ, **{ENROLLED_BOOTSTRAP_HEADER: None, RH: proof, **overrides})

    def document(self, response):
        headers, sep, body = response.partition(b"\r\n\r\n")
        self.assertTrue(headers.startswith(b"HTTP/1.1 200 OK\r\n"), "actual enrolled wire did not return 200")
        self.assertTrue(sep)
        self.assertIn(b"Cache-Control: no-store", headers)
        return json.loads(body)

    def test_actual_history_grant_no_send_fixed_snapshot_and_independent_revoke(self):
        text, later = "合成记录：周一\n海边 🌊", "之后的新消息不自动共享"
        self.ordinary(self.selected["id"], text)
        self.ordinary(self.other["id"], "其他会话不共享")
        self.assistant.save_memory("保存的记忆不共享")
        root = self.make_root()
        app = None
        try:
            app = self.attach(root)
            panel = app._outbound_ui._history_preview
            cookie = self.confirm()
            self.assertFalse(panel.frame.winfo_manager())
            self.assertEqual(self.history_boot(cookie), b"")
            scope = self.scope_from_gui(root, app)
            root.update()
            self.assertTrue(panel._button.winfo_viewable())
            self.assertTrue(panel._revoke_button.instate(["disabled"]))
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._button.invoke()
            first = panel._shown
            self.assertIsNotNone(first)
            self.assertIs(self.owner._history_shown, first)
            self.assertEqual(panel._popup.title(), "核对本次手机只读范围")
            self.assertEqual(panel._preview.cget("state"), "disabled")
            visible = panel._preview.get("1.0", "end-1c")
            self.assertIn(text, visible)
            self.assertIn(OFFLINE, visible)
            self.assertNotIn("其他会话不共享", visible)
            self.assertNotIn("保存的记忆不共享", visible)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._close_popup()
            self.assertIsNone(self.owner._history_shown)
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._button.invoke()
            self.assertIsNot(panel._shown, first)
            panel.approve(first)  # Old queued action must never apply to a replacement.
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._popup.geometry("390x320")
            root.update()
            self.assertTrue(panel._approve_button.winfo_viewable())
            self.assertLessEqual(panel._approve_button.winfo_rooty() + panel._approve_button.winfo_height(),
                                 panel._popup.winfo_rooty() + panel._popup.winfo_height())
            panel._approve_button.invoke()
            permit = self.owner._history_grant
            self.assertIs(type(permit), EnrolledHistoryGrant)
            self.assertIs(panel._permit, permit)
            self.assertIs(permit._scope, scope)
            self.assertIsNone(panel._preview)
            self.assertIsNone(self.owner._history_shown)
            self.assertIsNone(self.owner._pairing._text_channel)
            self.assertIn("不代表手机在线或已经收到", panel._notice_label.cget("text"))
            self.assertTrue(panel._button.instate(["disabled"]))
            self.assertTrue(panel._revoke_button.instate(["!disabled"]))
            doc = self.document(self.history_boot(cookie))
            self.assertEqual(set(doc), {"thread_id", "history_scope", "history_proof", "expires_at"})
            self.assertEqual(doc["thread_id"], scope.thread)
            proof = doc["history_proof"]
            self.assertEqual(doc["expires_at"], permit.expires)
            self.ordinary(scope.thread, later)
            reply = self.document(self.history_read(cookie, proof))
            self.assertEqual(reply["messages"], [{"role":"user","text":text},
                                               {"role":"assistant","text":OFFLINE}])
            self.assertEqual(reply["history_scope"], doc["history_scope"])
            self.assertEqual(self.history_read(cookie, proof, cert=self.probe), b"")
            self.assertEqual(self.history_read(cookie, "0" * 64), b"")
            self.assertEqual(self.boot(cookie, path="/api/mobile/enrolled/chat/send", body=b"{}"), b"")
            panel._revoke_button.invoke()
            self.assertIsNone(self.owner._history_grant)
            self.assertIsNone(panel._permit)
            self.assertIn("已撤回只读共享", panel._notice_label.cget("text"))
            self.assertEqual(self.history_boot(cookie), b"")
            self.assertEqual(self.history_read(cookie, proof), b"")
            self.status(cookie, scope)  # BOOT still valid, no re-pair/re-grant.
            panel._button.invoke()
            self.assertIn(later, panel._preview.get("1.0", "end-1c"))
            panel._approve_button.invoke()
            next_proof = self.document(self.history_boot(cookie))["history_proof"]
            self.assertNotEqual(next_proof, proof)
            self.assertEqual(self.history_read(cookie, proof), b"")
        finally:
            self.clean(root, app)

    def test_changed_rows_same_name_selection_and_deadline_refuse_old_review(self):
        self.ordinary(self.selected["id"], "选中一号")
        self.ordinary(self.other["id"], "隔离二号")
        with self.assistant._tx(True):
            self.assistant._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                       (self.selected["title"], self.other["id"]))
        root = self.make_root()
        app = None
        try:
            app = self.attach(root)
            cookie = self.confirm()
            scope = self.scope_from_gui(root, app)
            panel = app._outbound_ui._history_preview
            panel._button.invoke()
            self.assertIn("选中一号", panel._preview.get("1.0","end-1c"))
            self.assertNotIn("隔离二号", panel._preview.get("1.0","end-1c"))
            self.ordinary(scope.thread, "过期的新行")
            panel._approve_button.invoke()
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._button.invoke()
            self.select_thread(app, self.other["id"])
            self.select_thread(app, self.selected["id"])
            self.assertIsNone(panel._popup)
            self.assertIsNone(panel._preview)
            self.assertIsNone(self.owner._history_shown)
            self.assertEqual(self.history_boot(cookie), b"")
            scope = self.scope_from_gui(root, app)
            panel._button.invoke()
            self.assertIsNotNone(panel._shown)
            object.__setattr__(panel._shown, "_deadline", monotonic() - 1)
            # Stale physical button fires before any background timer.
            panel._approve_button.invoke()
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
            panel._button.invoke()
            panel._approve_button.invoke()
            proof = self.document(self.history_boot(cookie))["history_proof"]
            root.withdraw()
            self.pump(root, lambda: self.owner._grant is None and panel._permit is None)
            self.assertEqual(self.history_read(cookie, proof), b"")
        finally:
            self.clean(root, app)

    def test_preview_only_and_explicit_but_empty_review_leave_wire_closed(self):
        root = self.make_root()
        app = None
        try:
            with self.assertRaisesRegex(ValueError, "独立核验的直接连接"):
                open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner,
                                           share_history=True, preview_history=True)
            self.assertEqual(root.winfo_children(), [])
            app = self.attach(root)
            cookie = self.confirm()
            self.scope_from_gui(root, app)
            panel = app._outbound_ui._history_preview
            panel._button.invoke()
            self.assertEqual(panel._preview.get("1.0", "end-1c"), "")
            self.assertTrue(panel._approve_button.instate(["disabled"]))
            panel._approve_button.invoke()
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
        finally:
            self.clean(root, app)

    def test_explicit_local_preview_cannot_grant_even_when_listener_enabled(self):
        self.ordinary(self.selected["id"], "本机预览")
        root = self.make_root()
        app = None
        try:
            app = open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner,
                                              preview_history=True)
            cookie = self.confirm()
            self.scope_from_gui(root, app)
            panel = app._outbound_ui._history_preview
            self.assertIsNone(panel._revoke_button)
            panel._button.invoke()
            self.assertEqual(panel._popup.title(), "仅本机预览（手机不可见）")
            self.assertIsNone(panel._approve_button)
            self.assertIsNone(self.owner._history_shown)
            self.assertIsNone(self.owner._history_grant)
            self.assertEqual(self.history_boot(cookie), b"")
        finally:
            self.clean(root, app)

    def test_existing_send_and_history_grants_are_independently_revocable(self):
        from mobile_enrolled_text import open_enrolled_text_channel, REPLY_ROUTE, TEXT_HEADER
        from mobile_loopback_text_provider import LoopbackMobileTextProvider
        self.ordinary(self.selected["id"], "单独的历史记录")
        provider = LoopbackMobileTextProvider("synthetic-unused", 34391, enabled=True)
        channel = open_enrolled_text_channel(enabled=True, confirmed=True, owner=self.owner, local_model=provider)
        self.assertIsNotNone(channel)
        self.addCleanup(channel.close)
        root = self.make_root()
        app = None
        try:
            with patch.object(provider, "_call", side_effect=AssertionError("no model call")) as call:
                app = open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                                  owner=self.owner, send_channel=channel, share_history=True)
                cookie = self.confirm()
                scope = self.scope_from_gui(root, app)
                desktop = app._outbound_ui
                history, send = desktop._history_preview, desktop._send
                self.assertEqual(channel.snapshot(scope), "off")
                self.assertEqual(self.history_boot(cookie), b"")
                with patch("tkinter.messagebox.askyesno", return_value=True):
                    send._allow.invoke()
                permit = channel._permission
                self.assertIsNotNone(permit)
                self.assertEqual(self.history_boot(cookie), b"")  # SEND does not authorize history.
                history._button.invoke()
                history._approve_button.invoke()
                first = self.document(self.history_boot(cookie))["history_proof"]
                self.assertIs(channel._permission, permit)
                history._revoke_button.invoke()
                self.assertIs(channel._permission, permit)
                self.assertEqual(self.history_read(cookie, first), b"")
                ready = self.document(self.boot(cookie, path=REPLY_ROUTE,
                                         **{ENROLLED_BOOTSTRAP_HEADER: None, TEXT_HEADER:"v1"}))
                self.assertEqual(ready["state"], "send_ready")
                history._button.invoke()
                history._approve_button.invoke()
                second = self.document(self.history_boot(cookie))["history_proof"]
                exact = self.owner._history_grant
                send._revoke.invoke()
                self.assertIsNone(channel._permission)
                self.assertIs(self.owner._history_grant, exact)
                self.assertIn("单独的历史记录",
                              [row["text"] for row in self.document(self.history_read(cookie, second))["messages"]])
                call.assert_not_called()
        finally:
            self.clean(root, app)


class NativeDirectHistoryDisabled(fixture.NativeLocalHistoryPreview):
    def test_listener_not_enabled_refuses_share_controls_before_tk(self):
        root = self.make_root()
        try:
            with self.assertRaisesRegex(ValueError, "独立核验的直接连接"):
                open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service, owner=self.owner,
                                           share_history=True)
            self.assertEqual(root.winfo_children(), [])
        finally:
            self.clean(root, None)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(cls(name) for cls in (NativeDirectHistory, NativeDirectHistoryDisabled)
                              for name in cls.__dict__ if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
