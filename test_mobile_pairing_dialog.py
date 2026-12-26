"""Exercise actual native widgets and on-disk local owner pairing."""
import gc
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
except ImportError:
    tk = None

from mobile_pairing_owner import OwnerMobilePairing
from mobile_sessions import MobileSessionStore


@unittest.skipIf(tk is None, "Python Tk is not installed")
class MobilePairingDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            if ("no display name" in str(exc) or "couldn't connect to display" in str(exc)):
                raise unittest.SkipTest("native Tk display is not available") from exc
            raise
        cls.addClassCleanup(cls._close_root)
        cls.root.withdraw()
        from mobile_pairing_dialog import MobilePairingDialog
        cls.panel_type = MobilePairingDialog

    @classmethod
    def _close_root(cls):
        try:
            cls.root.destroy()
        finally:
            cls.root = None
            gc.collect()

    def setUp(self):
        self.now = 100
        self.monotonic = 0
        self.ready = True
        tmp = self.enterContext(TemporaryDirectory())
        self.file = Path(tmp) / "phone.sqlite"
        self.sessions = self._store()
        # Run after dialog/host destruction, but still on the Tk owner
        # thread; later HTTP workers must not finalize these StringVars.
        self.addCleanup(self._collect_tk_objects)
        self.begin()

    def _collect_tk_objects(self):
        self.panel = None
        gc.collect()

    def _store(self):
        return MobileSessionStore(self.file, "native-pairing-fixture", now=lambda: self.now)

    def begin(self, enabled=True):
        ctl = OwnerMobilePairing(self.sessions, private_transport_ready=lambda: self.ready) if enabled else None
        self.panel = self.panel_type(self.root, ctl, clock=lambda: self.monotonic)
        self.addCleanup(self._close, self.panel)

    @staticmethod
    def _close(panel):
        if panel.winfo_exists():
            panel.destroy()

    def _click_confirm(self, button, allow=True):
        with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=allow) as confirm:
            button.invoke()
            confirm.assert_called_once()
            self.assertIs(confirm.call_args.kwargs["parent"], self.panel)
            self.assertEqual(confirm.call_args.kwargs["default"], "no")

    def _claim(self):
        self._click_confirm(self.panel._invite_button)
        secret = self.panel._invite_secret.get()
        self.assertEqual(len(secret), 43)
        self.assertIn("秒后失效", self.panel._invite_hint.get())
        claim = self.sessions.claim_invite(secret)
        self.assertIsNotNone(claim)
        self.panel._refresh()
        self.assertEqual(self.panel._invite_secret.get(), "")
        self.assertEqual(self.panel._desk_code.get(), "本机显示：" + claim.comparison_code)
        return claim

    def _phone(self):
        claim = self._claim()
        self.panel._phone_code.set(claim.comparison_code)
        self.panel._approve_button.invoke()
        device = self.sessions.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(device)
        self.panel._refresh()
        return device

    def test_assistant_window_button_opens_and_reuses_local_disabled_panel(self):
        from types import SimpleNamespace
        from assistant_desktop import AssistantWindow

        host = tk.Toplevel(self.root)
        self.addCleanup(host.destroy)
        with patch.object(host, "after"):
            app = AssistantWindow(host, SimpleNamespace(port=1))
        app.mobile_button.invoke()
        panel = app._mobile_dialog
        self.assertTrue(panel.winfo_exists())
        self.assertTrue(panel._invite_button.instate(["disabled"]))
        app.mobile_button.invoke()
        self.assertIs(app._mobile_dialog, panel)
        panel.destroy()
        app.mobile_button.invoke()
        self.assertIsNot(app._mobile_dialog, panel)
        self.assertTrue(app._mobile_dialog.winfo_exists())

    def test_default_disabled_no_session_initialized(self):
        self.panel.destroy()
        self.begin(enabled=False)
        self.assertTrue(self.panel._invite_button.instate(["disabled"]))
        self.assertTrue(self.panel._revoke_all_button.instate(["disabled"]))
        self.assertEqual(self.panel._status.get(), "手机未连接 · 私有连接未启用")
        self.assertEqual(self.panel._invite_button.winfo_manager(), "")
        self.assertEqual(self.panel._device_frame.winfo_manager(), "")
        self.assertEqual(self.panel._revoke_all_button.winfo_manager(), "")
        self.assertIsNone(self.panel._timer)
        self.assertEqual(self.panel._invite_secret.get(), "")
        self.assertIsNone(self.sessions.pending_pair())

    def test_phone_request_and_approval_are_not_a_paired_device_until_redeem(self):
        self._click_confirm(self.panel._invite_button, allow=False)
        self.assertEqual(self.panel._invite_secret.get(), "")
        claim = self._claim()
        wrong = "000000" if claim.comparison_code != "000000" else "111111"
        self.panel._phone_code.set(wrong)
        self.panel._approve_button.invoke()
        self.assertIn("不匹配", self.panel._notice.get())
        self.assertIsNone(self.sessions.redeem_claim(claim.claim_secret))
        self.panel._phone_code.set(claim.comparison_code)
        self.panel._approve_button.invoke()
        self.assertIn("已同意", self.panel._notice.get())
        self.assertNotIn("设备已配对", self.panel._status.get())
        self.assertEqual(self.panel._device_buttons, {})
        actual = self.sessions.redeem_claim(claim.claim_secret)
        self.assertIsNotNone(actual)
        self.panel._refresh()
        self.assertIn("不代表当前在线", self.panel._status.get())
        self.assertEqual(set(self.panel._device_buttons), {actual.device_id})

    def test_replacement_while_withdraw_dialog_is_open_keeps_new_approval(self):
        first = self._claim()
        self.panel._phone_code.set(first.comparison_code)
        self.panel._approve_button.invoke()
        self.assertTrue(self.panel._awaiting_frame.winfo_manager())
        newer = []
        def replace_while_confirming(*args, **kwargs):
            next_claim = self.sessions.claim_invite(self.sessions.new_invite())
            current = self.sessions.pending_pair()
            self.assertTrue(self.sessions.approve_pair(current.pair_id, next_claim.comparison_code))
            newer.append(next_claim)
            self.panel._refresh()  # A normal idle timer can tick inside the modal.
            return True
        with patch("mobile_pairing_dialog.messagebox.askyesno", side_effect=replace_while_confirming):
            self.panel._withdraw_button.invoke()
        self.assertIn("未更改任何设备", self.panel._notice.get())
        self.assertIsNone(self.sessions.redeem_claim(first.claim_secret))
        self.assertIsNotNone(self.sessions.redeem_claim(newer[0].claim_secret))
        self.panel._refresh()
        self.assertEqual(self.panel._awaiting_frame.winfo_manager(), "")
        self.assertEqual(len(self.panel._device_buttons), 1)

    def test_stale_request_and_expiry_fail_closed_and_invite_is_transient(self):
        first = self._claim()
        old = self.panel._comparison
        second = self.sessions.claim_invite(self.sessions.new_invite())
        self.assertIsNotNone(second)
        self.panel._phone_code.set(first.comparison_code)
        self.assertIs(self.panel._comparison, old)
        self.panel._approve_button.invoke()
        self.assertIn("失效", self.panel._notice.get())
        self.assertIsNone(self.sessions.redeem_claim(first.claim_secret))
        self.assertIsNone(self.sessions.redeem_claim(second.claim_secret))
        self.assertEqual(self.panel._desk_code.get(), "本机显示：" + second.comparison_code)
        self.assertEqual(self.panel._phone_code.get(), "")
        self.panel._reject_button.invoke()
        self.assertIsNone(self.sessions.pending_pair())
        self._click_confirm(self.panel._invite_button)
        self.assertTrue(self.panel._invite_secret.get())
        self.monotonic += 121
        self.panel._refresh()
        self.assertEqual(self.panel._invite_secret.get(), "")
        self.assertEqual(self.panel._invite_frame.winfo_manager(), "")
        self._click_confirm(self.panel._invite_button)
        self.assertTrue(self.panel._invite_secret.get())
        variable = self.panel._invite_secret
        self.panel.destroy()
        self.assertEqual(variable.get(), "")

    def test_device_rows_keep_identity_only_across_verified_snapshots(self):
        first = self._phone()
        original = self.panel._device_buttons[first.device_id]
        second = self._phone()
        # Adding a peer must not invalidate the existing native control.
        self.assertIs(self.panel._device_buttons[first.device_id], original)
        # A failed owner read is not a verified list: leave no stale actions
        # or labels. Recovery must create fresh controls rather than reuse one.
        with patch.object(self.panel._controller, "snapshot", side_effect=OSError):
            self.assertFalse(self.panel._refresh())
        self.assertFalse(original.winfo_exists())
        self.assertEqual(self.panel._device_buttons, {})
        self.assertEqual([child.cget("text") for child in self.panel._device_frame.pack_slaves()],
                         ["设备列表暂不可用"])
        self.assertTrue(self.panel._refresh())
        self.assertIsNot(self.panel._device_buttons[first.device_id], original)
        self.assertEqual(set(self.panel._device_buttons), {first.device_id, second.device_id})
        self.assertEqual(self.panel._device_frame.pack_slaves(),
                         [self.panel._device_buttons[device].master for device in self._store().devices()])

    def test_precise_offline_revoke_and_revoke_all_cancel_outstanding_invite(self):
        first, second = self._phone(), self._phone()
        self.ready = False
        self.panel._refresh()
        self.assertTrue(self.panel._invite_button.instate(["disabled"]))
        self._click_confirm(self.panel._device_buttons[first.device_id], allow=False)
        self.assertEqual(set(self._store().devices()), {first.device_id, second.device_id})
        self._click_confirm(self.panel._device_buttons[first.device_id])
        self.assertEqual(self._store().devices(), (second.device_id,))
        self.ready = True
        self.panel._refresh()
        self._click_confirm(self.panel._invite_button)
        invite = self.panel._invite_secret.get()
        self.assertTrue(invite)
        self._click_confirm(self.panel._revoke_all_button, allow=False)
        self.assertEqual(self._store().devices(), (second.device_id,))
        self._click_confirm(self.panel._revoke_all_button)
        self.assertEqual(self.panel._invite_secret.get(), "")
        self.assertEqual(self._store().devices(), ())
        self.assertIsNone(self.sessions.claim_invite(invite))


if __name__ == "__main__":
    unittest.main()
