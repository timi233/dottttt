"""Headful installed desktop entry + actual TLS/SQLite, all data synthetic."""
from contextlib import closing
from dataclasses import replace
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore, OFFLINE
import test_windows_launcher_mobile_owner as base_fixture

BOOT = "/api/mobile/history/bootstrap"
READ = "/api/mobile/history/read"
BH, RH = "x-dot-mobile-history-bootstrap", "x-dot-mobile-history-proof"


class NativeRecentTextTest(unittest.TestCase):
    setUp = base_fixture.InstalledMobileOwnerTest.setUp
    _close_root = base_fixture.InstalledMobileOwnerTest._close_root
    installed = base_fixture.InstalledMobileOwnerTest.installed
    pump = base_fixture.InstalledMobileOwnerTest.pump
    pair_using_panel = base_fixture.InstalledMobileOwnerTest.pair_using_panel
    post = base_fixture.InstalledMobileOwnerTest.post
    configured = True

    def approved(self):
        return replace(base_fixture.InstalledMobileOwnerTest.approved(self), enable_history_view=self.configured)

    def ordinary_turn(self, thread, text):
        with closing(AssistantStore(self.db)) as store:
            outcome = AssistantAPI(store).handle("POST", ROOT + "/threads/" + thread + "/turns",
                                                 {"id": str(uuid4()), "text": text})
            self.assertEqual(outcome["turn"]["state"], "complete")

    def open_review(self, phone):
        self.panel._history_buttons[phone.device_id].invoke()
        return self.panel._history_dialog

    def share_status(self, phone):
        with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
            self.panel._share_buttons[phone.device_id].invoke()

    def bootstrap(self, host, cookie):
        return self.post(host, BOOT, {}, cookie=cookie, extra={BH: "v1"})

    def test_no_entry_and_no_proof_in_unconfigured_trusted_launcher(self):
        self.configured = False
        with self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            self.share_status(phone)
            self.assertFalse(self.panel._history_buttons)
            self.assertIsNone(getattr(host, "history_controls", None))
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)

    def test_default_closed_exact_preview_one_click_grant_and_revoke_no_send(self):
        text, foreign, future = "周末集合：\n海边 🌊", "另一会话的文字", "之后的新消息"
        self.ordinary_turn(self.thread, text)
        self.ordinary_turn(self.other, foreign)
        with patch("server.ask_model", side_effect=AssertionError("model must not run")), self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            self.assertIsNone(self.open_review(phone))
            self.share_status(phone)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
            popup = self.open_review(phone)
            self.assertEqual(popup._preview.cget("state"), "disabled")
            original = popup._preview.get("1.0", "end-1c")
            self.assertIn(text, original)
            self.assertIn(OFFLINE, original)
            self.assertNotIn(foreign, original)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
            popup._cancel.invoke()
            self.assertIsNone(popup._view)
            self.assertIsNone(popup._preview)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
            popup = self.open_review(phone)
            popup._action.invoke()
            self.assertEqual(host.owner_controls.snapshot(phone, self.thread).state, "available")
            status, proof, _ = self.bootstrap(host, cookie)
            self.assertEqual(status, 200)
            self.ordinary_turn(self.thread, future)
            status, result, _ = self.post(host, READ, {}, cookie=cookie, extra={RH: proof["history_proof"]})
            self.assertEqual((status, result["messages"]),
                             (200, [{"role":"user","text":text}, {"role":"assistant","text":OFFLINE}]))
            popup = self.open_review(phone)
            self.assertNotIn(future, popup._preview.get("1.0", "end-1c"))
            self.assertEqual(popup._action.cget("text"), "撤回只读共享")
            popup._action.invoke()
            self.assertIn("已撤回", self.panel._notice.get())
            self.assertEqual(self.post(host, READ, {}, cookie=cookie, extra={RH: proof["history_proof"]})[0], 403)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)

    def test_stale_desktop_selection_and_changed_rows_cannot_grant(self):
        self.ordinary_turn(self.thread, "原预览")
        with self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            self.share_status(phone)
            popup = self.open_review(phone)
            self.window.activate(self.other)
            self.window.activate(self.thread)
            self.assertTrue(popup._closed)
            self.assertIsNone(popup._view)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
            popup = self.open_review(phone)
            self.ordinary_turn(self.thread, "新消息绝不可通过旧预览")
            popup._action.invoke()
            self.assertTrue(popup._closed)
            self.assertIn("未确认更改", self.panel._notice.get())
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)

    def test_empty_review_no_grant_and_two_same_titles_are_distinguished(self):
        with closing(AssistantStore(self.db)) as store:
            store._db.execute("UPDATE assistant_threads SET title=? WHERE id=?", ("已经选定的会话", self.other))
        with self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            # Status sharing has its separate pre-existing strict title rule.
            # Here the owner has already scoped this actual phone to this ID.
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            popup = self.open_review(phone)
            self.assertEqual(popup._target.thread, self.thread)
            self.assertTrue(popup._action.instate(["disabled"]))
            popup._action.invoke()
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
            popup._cancel.invoke()
            self.ordinary_turn(self.thread, "选中的同名会话")
            self.ordinary_turn(self.other, "另一同名会话")
            popup = self.open_review(phone)
            rendered = popup._preview.get("1.0","end-1c")
            self.assertIn("选中的同名会话", rendered)
            self.assertNotIn("另一同名会话", rendered)
            self.assertFalse(popup._action.instate(["disabled"]))
            popup._cancel.invoke()

    def test_revoke_pairing_closes_preview_no_background_history_read_and_small_controls_visible(self):
        self.ordinary_turn(self.thread, "只用于核对的文字")
        with self.installed(1) as (host, _):
            phone, cookie = self.pair_using_panel()
            self.share_status(phone)
            popup = self.open_review(phone)
            popup.geometry("360x290")
            self.root.update()
            for button in (popup._action, popup._cancel):
                self.assertTrue(button.winfo_viewable())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                     popup.winfo_rooty() + popup.winfo_height())
            finished = []
            self.root.after(900, lambda: finished.append(True))
            with patch.object(host.history_controls, "snapshot", wraps=host.history_controls.snapshot) as reads:
                self.pump(lambda: finished)
                self.assertEqual(reads.call_count, 0)
                self.assertFalse(popup._closed)
                with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                    self.panel._device_buttons[phone.device_id].invoke()
            self.assertTrue(popup._closed)
            self.assertIsNone(popup._view)
            self.assertIsNone(popup._preview)
            self.assertEqual(self.bootstrap(host, cookie)[0], 403)
