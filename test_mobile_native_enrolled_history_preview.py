"""Actual source pilot Tk/mTLS/SQLite; local review is never handset delivery."""
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, ROOT
from assistant_store import OFFLINE
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
from mobile_enrolled_conversation_scope import EnrolledConversationGrant
import test_mobile_native_enrolled_desktop as fixture


class NativeLocalHistoryPreview(fixture.EnrolledDesktopPilotNative):
    def attach(self, root, *, enabled=True):
        return open_enrolled_desktop_pilot(enabled=True, root=root, service=self.service,
                                          owner=self.owner, preview_history=enabled)

    def ordinary(self, thread, text):
        result = AssistantAPI(self.assistant).handle(
            "POST", ROOT + "/threads/" + thread + "/turns", {"id": str(uuid4()), "text": text})
        self.assertEqual(result["turn"]["state"], "complete")

    def scope_from_gui(self, root, app):
        self.pump(root, lambda: len(app.thread_rows) == 2 and not app.active)
        self.select_thread(app, self.selected["id"])
        self.pump(root, lambda: not app.active)
        app.mobile_button.invoke()
        window = app._outbound_ui._review
        self.assertIsNotNone(window)
        window._approve.invoke()
        scope = app._outbound_ui._grant
        self.assertIs(type(scope), EnrolledConversationGrant)
        return scope

    def assert_no_history_wire(self, cookie):
        for p in ("/api/mobile/history/bootstrap", "/api/mobile/history/read",
                  "/api/mobile/enrolled/history/bootstrap", "/api/mobile/enrolled/history/read",
                  "/api/mobile/enrolled/chat/history"):
            with self.subTest(path=p):
                self.assertEqual(self.boot(cookie, path=p), b"")

    def test_no_default_mount_no_enrolled_wire(self):
        root = self.make_root()
        app = None
        try:
            app = self.attach(root, enabled=False)
            cookie = self.confirm()
            scope = self.scope_from_gui(root, app)
            self.assertIsNone(app._outbound_ui._history_preview)
            self.status(cookie, scope)
            self.assert_no_history_wire(cookie)
        finally:
            self.clean(root, app)

    def test_true_native_local_preview_has_no_share_or_send_permission(self):
        text = "合成记录：周末出发\n湖边 🌊"
        self.ordinary(self.selected["id"], text)
        self.ordinary(self.other["id"], "另一会话不可核对")
        self.assistant.save_memory("非会话记忆不可核对")
        root = self.make_root()
        app = None
        try:
            app = self.attach(root)
            panel = app._outbound_ui._history_preview
            cookie = self.confirm()
            self.assertFalse(panel.frame.winfo_manager())
            self.assertIsNone(self.owner._grant)
            with patch.object(self.owner, "grant_history", side_effect=AssertionError("no history grant")) as grant, \
                    patch.object(self.owner, "history_review", wraps=self.owner.history_review) as read:
                scope = self.scope_from_gui(root, app)
                root.update()
                self.assertTrue(panel._button.winfo_viewable())
                read.assert_not_called()
                panel._button.invoke()
                read.assert_called_once_with(scope, preview_only=True)
                popup = panel._popup
                self.assertIsNotNone(popup)
                self.assertEqual(popup.title(), "仅本机预览（手机不可见）")
                self.assertEqual(panel._preview.cget("state"), "disabled")
                content = panel._preview.get("1.0", "end-1c")
                self.assertIn(text, content)
                self.assertIn(OFFLINE, content)
                self.assertNotIn("Existing original text stays on the desktop.", content)
                self.assertNotIn("另一会话不可核对", content)
                self.assertNotIn("非会话记忆不可核对", content)
                self.status(cookie, scope)
                self.assert_no_history_wire(cookie)
                self.assertIsNone(self.owner._pairing._text_channel)
                self.assertIsNone(self.owner._history_shown)
                self.assertIsNone(self.owner._history_grant)
                # Trigger passive metadata update; no fresh transcript query,
                # no DOM/OS side effects, no grant creation or renewal.
                ticked = []
                root.after(900, lambda: ticked.append(True))
                self.pump(root, lambda: ticked)
                read.assert_called_once()
                self.assertIs(panel._popup, popup)
                panel._close_popup()
                self.assertIsNone(panel._preview)
                self.assertIsNone(panel._popup)
                grant.assert_not_called()
        finally:
            self.clean(root, app)

    def test_same_name_switch_and_unpair_hide_old_text_immediately(self):
        with self.assistant._tx(True):
            self.assistant._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                       (self.selected["title"], self.other["id"]))
        self.ordinary(self.selected["id"], "选中的同名会话原文")
        self.ordinary(self.other["id"], "另一同名会话原文")
        root = self.make_root()
        app = None
        try:
            app = self.attach(root)
            cookie = self.confirm()
            scope = self.scope_from_gui(root, app)
            panel = app._outbound_ui._history_preview
            panel._button.invoke()
            self.assertIn("选中的同名会话原文", panel._preview.get("1.0", "end-1c"))
            self.assertNotIn("另一同名会话原文", panel._preview.get("1.0", "end-1c"))
            self.select_thread(app, self.other["id"])
            self.select_thread(app, self.selected["id"])
            self.assertIsNone(panel._popup)
            self.assertIsNone(panel._preview)
            self.assertFalse(panel.frame.winfo_manager())
            self.assertEqual(self.boot(cookie), b"")
            self.assertIsNone(self.owner._grant)
            next_scope = self.scope_from_gui(root, app)
            self.assertIsNot(next_scope, scope)
            panel._button.invoke()
            self.assertIsNotNone(panel._popup)
            phone = self.owner.phone()
            self.assertTrue(self.sessions.revoke(phone.device_id))
            self.pump(root, lambda: self.owner._grant is None)
            self.assertIsNone(panel._preview)
            self.assertIsNone(panel._popup)
            self.assert_no_history_wire(cookie)
        finally:
            self.clean(root, app)

    def test_invalid_opt_in_rejected_before_creating_gui_and_empty_preview_is_truthful(self):
        root = self.make_root()
        app = None
        try:
            with self.assertRaisesRegex(ValueError, "文字预览仅在已验证本机试点"):
                self.attach(root, enabled=1)
            self.assertEqual(root.winfo_children(), [])
            # Unknown or relay native capability is not the eligible local
            # channel type, even if it claims to have valid permission data.
            from types import SimpleNamespace
            self.owner._pairing._text_channel = SimpleNamespace(_relay=None)
            try:
                with self.assertRaisesRegex(ValueError, "文字预览仅在已验证本机试点"):
                    self.attach(root)
                self.assertEqual(root.winfo_children(), [])
            finally:
                self.owner._pairing._text_channel = None
            app = self.attach(root)
            cookie = self.confirm()
            self.scope_from_gui(root, app)
            panel = app._outbound_ui._history_preview
            panel._button.invoke()
            self.assertIsNotNone(panel._popup)
            self.assertEqual(panel._preview.get("1.0", "end-1c"), "")
            self.assert_no_history_wire(cookie)
            root.withdraw()
            self.pump(root, lambda: panel._popup is None and self.owner._grant is None)
            self.assertIsNone(panel._preview)
        finally:
            self.clean(root, app)

    def test_owner_deadline_and_busy_metadata_retire_preview_without_content_poll(self):
        self.ordinary(self.selected["id"], "这段文字只在电脑核对")
        root = self.make_root()
        app = None
        try:
            app = self.attach(root)
            cookie = self.confirm()
            scope = self.scope_from_gui(root, app)
            desktop = app._outbound_ui
            panel = desktop._history_preview
            panel._button.invoke()
            self.assertIsNotNone(panel._popup)
            with patch.object(self.owner, "history_review", wraps=self.owner.history_review) as read:
                # Simulate exactly the existing metadata gate's busy outcome:
                # the GUI updates state but cannot re-read or grant any text.
                desktop._show_grant(True, verified=False)
                self.assertIsNone(panel._preview)
                self.assertTrue(panel._button.instate(["disabled"]))
                panel._button.invoke()
                read.assert_not_called()
                desktop._show_grant(True, verified=True)
                self.assertIsNone(panel._popup)  # Never reopens automatically.
                panel._button.invoke()
                read.assert_called_once_with(scope, preview_only=True)
                self.assertIsNotNone(panel._preview)
                # Same exact owner cutoff, not a longer preview timeout.
                object.__setattr__(scope, "_deadline", monotonic() - 1)
                desktop._check_grant(desktop._revision, scope.thread)
                self.assertIsNone(panel._preview)
                self.assertIsNone(panel._popup)
                self.assertIsNone(self.owner._grant)
                read.assert_called_once()
            self.assertEqual(self.boot(cookie), b"")
        finally:
            self.clean(root, app)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(NativeLocalHistoryPreview(name)
                              for name in NativeLocalHistoryPreview.__dict__ if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
