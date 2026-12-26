"""Two isolated WebKit phone sessions and one real native owner panel over private TLS."""
from contextlib import ExitStack
import gc
import json
import tkinter as tk
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_pairing_dialog import MobilePairingDialog
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from test_mobile_local_provider_composed import _synthetic_provider


class PairedDeviceKeyboard(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_unrelated_phone_changes_keep_owner_focus_and_removed_row_goes_to_close(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            emit, events = host._server._emit, []
            def observe(conn, route, reply, body):
                if route in (CLAIM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    events.append((route, reply.status))
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            browsers = [fixture.TouchWindow(stack, self.cert) for _ in range(2)]
            for browser in browsers:
                browser.navigate(host.origin + "/mobile/pair/")
                browser.expect("document.querySelector('#invite:not(:disabled)')", "invitation unavailable")
            root = tk.Tk()
            stack.callback(gc.collect)
            stack.callback(root.destroy)
            panel = MobilePairingDialog(root, host.pairing)
            stack.callback(panel.destroy)
            root.update()
            def claim(browser):
                with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                    panel._invite_button.invoke()
                browser.act("document.querySelector('#invite').value=" + json.dumps(panel._invite_secret.get()) +
                            ";document.querySelector('#claim-action').click()")
                browser.expect("document.querySelector('#compare-step:not([hidden])')", "compare unavailable")
                panel._refresh()
                comparison = host.pairing.snapshot().comparison
                browser.expect("document.querySelector('#comparison-code').textContent===" + json.dumps(comparison.code),
                               "expected exact displayed comparison")
                panel._phone_code.set(comparison.code)
                panel._approve_button.invoke()
            def redeem(browser):
                # Mobile input must not focus an OS window on the desktop owner's display.
                browser.act("document.querySelector('#redeem-action').click()")
                browser.expect("location.pathname==='/mobile/chat/' && "
                               "document.querySelector('#connection-title').textContent==='未获得续聊权限'",
                               "pairing must not grant chat")
                panel._refresh()
                root.update()
            claim(browsers[0])
            redeem(browsers[0])
            (first,) = host.pairing.snapshot().phones
            claim(browsers[1])
            first_action = panel._device_buttons[first.device_id]
            first_action.focus_force()
            root.update()
            self.assertIs(root.focus_get(), first_action)
            redeem(browsers[1])
            self.assertIs(root.focus_get(), first_action, "pairing a second phone displaced the first phone's focused action")
            phones = host.pairing.snapshot().phones
            self.assertEqual(panel._device_frame.pack_slaves(),
                             [panel._device_buttons[p.device_id].master for p in phones])
            second, = [p for p in phones if p != first]
            with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                panel._device_buttons[second.device_id].invoke()
            root.update()
            self.assertIs(root.focus_get(), first_action, "removing a different phone displaced the owner")
            self.assertEqual(host.pairing.snapshot().phones, (first,))
            # Removing the selected row must not hand the keyboard to any
            # other phone or to the adjacent destructive 'unpair all' action.
            with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                first_action.invoke()
            root.update()
            focused = root.focus_get()
            self.assertIsNotNone(focused)
            self.assertEqual(focused.winfo_class(), "TButton")
            self.assertEqual(focused.cget("text"), "关闭")
            self.assertEqual(host.pairing.snapshot().phones, ())
            self.assertEqual(events, [(CLAIM_ROUTE, 200), (REDEEM_ROUTE, 200), (BOOTSTRAP_ROUTE, 403)] * 2)
            self.assertEqual(calls(), ())
            self.assertEqual(self.app.history(self.shared), [])


if __name__ == "__main__":
    unittest.main()
