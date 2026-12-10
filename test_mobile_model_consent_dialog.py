"""Real native Tk controls with a private temp workspace, never a phone or socket."""
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    tk = None

from assistant_store import AssistantStore
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_pairing_owner import PairedPhone
from mobile_readonly_protocol import TrustedMobileEndpoint
from server import Workbench


@unittest.skipIf(tk is None, "Python Tk is not installed")
class MobileModelPanelTextTests(unittest.TestCase):
    def test_scope_and_expiry_text_reject_invalid_value_without_echoing_it(self):
        from mobile_model_consent_dialog import MobileModelDialogTarget, _expiry_copy

        phone = PairedPhone("2" * 32)
        target = MobileModelDialogTarget(phone, "a" * 32, "已核对的 iPhone", "周五的计划")
        self.assertNotIn(phone.device_id, repr(target))
        self.assertNotIn(target.thread_id, repr(target))
        for malformed in ("", " ", "x\n另一台", "右转\u202eA", phone.device_id, target.thread_id):
            with self.assertRaisesRegex(ValueError, "exact native selection"):
                MobileModelDialogTarget(phone, target.thread_id, malformed, "周五的计划")
        for value in (None, True, -10, 2**77, "secret"):
            self.assertIsNone(_expiry_copy(value))
        self.assertRegex(_expiry_copy(1796909999), r"^到期时间：本机 \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}（UTC[+-]\d{2}:\d{2}）$")


@unittest.skipIf(tk is None, "Python Tk is not installed")
class MobileModelConsentDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            if "no display name" in str(exc) or "couldn't connect to display" in str(exc):
                raise unittest.SkipTest("native Tk display is not available") from exc
            raise
        cls.root.withdraw()
        cls.addClassCleanup(cls._close_root)
        from mobile_model_consent_dialog import MobileModelConsentDialog, MobileModelDialogTarget
        cls.panel_type = MobileModelConsentDialog
        cls.target_type = MobileModelDialogTarget

    @classmethod
    def _close_root(cls):
        try:
            cls.root.destroy()
        finally:
            cls.root = None
            gc.collect()

    def setUp(self):
        temp = Path(self.enterContext(TemporaryDirectory()))
        database = temp / "owner.sqlite"
        self.assistant = AssistantStore(database)
        self.addCleanup(self.assistant.close)
        workbench = Workbench(database)
        self.addCleanup(workbench.close)
        self.ready = True
        self.workspace = open_mobile_owner_workspace(enabled=True, assistant=self.assistant,
            workbench=workbench, private_transport_ready=lambda: self.ready,
            verify_private_directory=lambda p: p.parent.samefile(temp))
        self.addCleanup(self.workspace.stop)
        self.thread = self.assistant.new_thread("已有对话标题")["id"]
        self.other = self.assistant.new_thread("另一段对话")["id"]
        self.primary, self.session = self.pair()
        self.second, _ = self.pair()
        self.wall = int(time.time()) + 1
        self.workspace._sessions._now = lambda: self.wall
        self.guard = MobileModelLiveConsent(self.workspace._grants,
            endpoint=TrustedMobileEndpoint("https://127.0.0.1:45132"),
            binding_key=bytes(range(32)), enabled=True)
        self.controls = open_mobile_model_owner_control(enabled=True,
            workspace=self.workspace, consent=self.guard)
        self.target = self.target_type(self.primary, self.thread, "我的 iPhone", "周五的计划")
        self.addCleanup(self._reclaim)

    def _reclaim(self):
        # Tk objects and their Tcl variables must be freed on the UI thread.
        self.panel = None
        gc.collect()

    def pair(self):
        native = self.workspace.pairing
        before = set(native.snapshot().phones)
        invitation = native.new_invitation(confirmed=True)
        claim = self.workspace.transport.claim(invitation.secret, origin_acceptable=True)
        self.assertTrue(native.approve(native.snapshot().comparison, claim.comparison_code))
        cookie = self.workspace.transport.redeem(claim.claim_secret, origin_acceptable=True)
        chosen, = set(native.snapshot().phones) - before
        return chosen, cookie

    def share(self, phone, *scope):
        self.assertTrue(self.workspace.replace_status_scope(phone.device_id,
                        thread_ids=frozenset(scope), confirmed=True))

    def show(self, *, parent=None, **kwargs):
        self.panel = self.panel_type(self.root if parent is None else parent, **kwargs)
        self.addCleanup(self._close_panel, self.panel)
        self.root.update_idletasks()
        return self.panel

    @staticmethod
    def _close_panel(panel):
        if panel.winfo_exists():
            panel.destroy()

    def click(self, button, result=None, *, callback=None):
        opts = {"side_effect": callback} if callback is not None else {"return_value": result}
        with patch("mobile_model_consent_dialog.messagebox.askyesno", **opts) as box:
            button.invoke()
        box.assert_called_once()
        self.assertIs(box.call_args.kwargs["parent"], self.panel)
        self.assertEqual(box.call_args.kwargs["default"], "no")
        return box.call_args.args[1]

    def test_default_off_disables_controls_and_does_not_use_supplied_objects(self):
        with patch.object(type(self.controls), "snapshot", side_effect=AssertionError("used when off")) as peek:
            panel = self.show(controls=self.controls, target=object())
            self.assertIsNone(panel._timer)
            self.assertIn("未启用", panel._status.get())
            self.assertTrue(panel._allow_button.instate(["disabled"]))
            self.assertTrue(panel._revoke_button.instate(["disabled"]))
            panel._allow_button.invoke()
            panel._revoke_button.invoke()
            peek.assert_not_called()

    def test_allow_cancel_and_revoke_touch_only_the_displayed_scope(self):
        self.share(self.second, self.thread)
        self.assertEqual(self.controls.allow(self.second, self.thread,
                                            confirmed=True).state, "allowed")
        panel = self.show(enabled=True, controls=self.controls, target=self.target,
                          clock=lambda: self.wall)
        self.assertIn("没有", panel._status.get())
        self.assertTrue(panel._allow_button.instate(["disabled"]))
        self.share(self.primary, self.thread, self.other)
        panel._refresh()
        self.assertTrue(panel._allow_button.instate(["!disabled"]))
        for result in (False, 1):
            disclosure = self.click(panel._allow_button, result)
            self.assertIn("设备：我的 iPhone", disclosure)
            self.assertIn("对话：周五的计划", disclosure)
            self.assertIn("最长 15 分钟", disclosure)
            self.assertIn("未更改", panel._notice.get())
            self.assertEqual(self.controls.snapshot(self.primary, self.thread).state, "available")
        for raw in (self.primary.device_id, self.second.device_id, self.thread, self.other,
                    self.session.session_secret):
            self.assertNotIn(raw, disclosure)
        self.click(panel._allow_button, True)
        self.assertIn("已允许", panel._notice.get())
        self.assertRegex(panel._expiry.get(), r"到期时间：本机 .*（UTC[+-]")
        self.assertTrue(panel._revoke_button.instate(["!disabled"]))
        self.assertEqual(self.controls.snapshot(self.primary, self.other).state, "available")
        self.click(panel._revoke_button, False)
        self.assertEqual(self.controls.snapshot(self.primary, self.thread).state, "allowed")
        self.click(panel._revoke_button, True)
        self.assertIn("已撤回", panel._notice.get())
        self.assertEqual(panel._expiry.get(), "")
        self.assertEqual(self.controls.snapshot(self.primary, self.thread).state, "available")
        self.assertEqual(self.controls.snapshot(self.second, self.thread).state, "allowed")
        status = self.workspace.transport.status("/api/assistant",
                    session_secret=self.session.session_secret, origin_acceptable=True)
        self.assertEqual({t["id"] for t in json.loads(status.body)["threads"]},
                         {self.thread, self.other})

    def test_stale_confirmation_expiry_and_workspace_loss_are_fail_closed(self):
        self.share(self.primary, self.thread)
        panel = self.show(enabled=True, controls=self.controls, target=self.target,
                          clock=lambda: self.wall)

        def unshare_during_confirm(*_args, **_kwargs):
            self.share(self.primary)
            return True

        with patch.object(type(self.controls), "allow", side_effect=AssertionError("stale UI grant")) as act:
            self.click(panel._allow_button, callback=unshare_during_confirm)
            act.assert_not_called()
        self.assertIn("状态已变化", panel._notice.get())
        self.assertTrue(panel._allow_button.instate(["disabled"]))
        self.share(self.primary, self.thread)
        panel._refresh()
        self.click(panel._allow_button, True)
        grant = self.controls.snapshot(self.primary, self.thread)
        self.wall = grant.expires_at
        panel._refresh()
        self.assertEqual(panel._expiry.get(), "")
        self.assertEqual(panel._notice.get(), "")
        self.assertTrue(panel._revoke_button.instate(["disabled"]))
        self.assertTrue(panel._allow_button.instate(["!disabled"]))
        self.ready = False
        panel._refresh()
        self.assertTrue(panel._allow_button.instate(["disabled"]))
        self.assertTrue(panel._revoke_button.instate(["disabled"]))

    def test_visible_native_labels_use_local_names_not_internal_ids(self):
        parent = tk.Toplevel(self.root)
        self.addCleanup(parent.destroy)
        parent.geometry("640x420+12+12")
        self.root.update()
        self.share(self.primary, self.thread)
        panel = self.show(parent=parent, enabled=True, controls=self.controls, target=self.target,
                          clock=lambda: self.wall)
        self.root.update()
        self.assertTrue(panel.winfo_ismapped())
        def labels(widget):
            values = [widget.cget("text")] if isinstance(widget, ttk.Label) else []
            for child in widget.winfo_children():
                values.extend(labels(child))
            return values
        visible = labels(panel) + [panel._status.get(), panel._expiry.get(), panel._notice.get()]
        self.assertIn("设备　我的 iPhone", visible)
        self.assertIn("对话　周五的计划", visible)
        for secret in (self.thread, self.primary.device_id, self.session.session_secret):
            self.assertNotIn(secret, "\n".join(visible))

    def test_close_cancels_pending_confirmation_without_stopping_workspace(self):
        self.share(self.primary, self.thread)
        panel = self.show(enabled=True, controls=self.controls, target=self.target,
                          clock=lambda: self.wall)

        def close_before_confirm(*_args, **_kwargs):
            panel._close_button.invoke()
            return True

        self.click(panel._allow_button, callback=close_before_confirm)
        self.assertFalse(panel.winfo_exists())
        self.assertIsNone(panel._timer)
        self.assertEqual(self.controls.snapshot(self.primary, self.thread).state, "available")


if __name__ == "__main__":
    unittest.main()
