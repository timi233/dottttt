"""Two disposable WebKit profiles, a reopened native owner and a real local HTTPS/SQLite host."""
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


class AwaitingExchange(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_reopen_and_withdraw_only_the_unfinished_pairing(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                if route in (CLAIM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    wire.append((route,reply.status))
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            first, second = [fixture.TouchWindow(stack,self.cert) for _ in range(2)]
            for b in (first,second):
                b.navigate(host.origin+"/mobile/pair/")
                b.expect("document.querySelector('#invite:not(:disabled)')","pairing page not ready")
            root = tk.Tk()
            stack.callback(gc.collect)
            stack.callback(root.destroy)
            def open_panel():
                panel = MobilePairingDialog(root,host.pairing)
                stack.callback(lambda: panel.destroy() if panel.winfo_exists() else None)
                root.update()
                return panel
            panel = open_panel()
            def approve(b):
                with patch("mobile_pairing_dialog.messagebox.askyesno",return_value=True):
                    panel._invite_button.invoke()
                b.act("document.querySelector('#invite').value="+json.dumps(panel._invite_secret.get())+
                      ";document.querySelector('#claim-action').click()")
                b.expect("!document.querySelector('#compare-step').hidden","no comparison")
                panel._refresh()
                code = host.pairing.snapshot().comparison.code
                b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(code),"wrong comparison")
                panel._phone_code.set(code)
                panel._approve_button.invoke()
                root.update()
            approve(first)
            first.act("document.querySelector('#redeem-action').click()")
            first.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","paired with no grant")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            first.act("document.querySelector('#connection-action').click()")
            first.expect("document.querySelector('#connection-title').textContent==='已核对当前会话'","first phone authorized")
            approve(second)
            self.assertIsNone(host.pairing.snapshot().comparison)
            self.assertEqual(host.pairing.snapshot().phones,(phone,))
            panel.destroy()
            panel = open_panel()
            self.assertIn("等待手机",panel._status.get(),
                          "reopened owner hid the unexchanged approval beside the already paired phone")
            self.assertEqual(panel._desk_code.get(),"")
            self.assertEqual(panel._invite_secret.get(),"")
            self.assertTrue(panel._withdraw_button.winfo_ismapped())
            self.assertEqual(wire,[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200),(BOOTSTRAP_ROUTE,403),
                                   (BOOTSTRAP_ROUTE,200),(CLAIM_ROUTE,200)])
            with patch("mobile_pairing_dialog.messagebox.askyesno",return_value=False) as confirm:
                panel._withdraw_button.invoke()
                self.assertEqual(confirm.call_args.kwargs["default"],"no")
            self.assertTrue(panel._withdraw_button.winfo_ismapped())
            with patch("mobile_pairing_dialog.messagebox.askyesno",return_value=True):
                panel._withdraw_button.invoke()
            root.update()
            self.assertFalse(panel._withdraw_button.winfo_ismapped())
            self.assertIn("已撤回",panel._notice.get())
            second.act("document.querySelector('#redeem-action').click()")
            second.expect("document.querySelector('#pair-status').textContent.includes('还不能完成配对')","withdrawn second phone not refused")
            first.act("document.body.dataset.previousDocument='yes'")
            first.navigate(host.origin+"/mobile/chat/")
            first.expect("!document.body?.dataset.previousDocument && "
                         "document.querySelector('#connection-title')?.textContent==='已核对当前会话'",
                         "new page could not verify the first phone's original grant")
            self.assertEqual(wire[-2:],[(REDEEM_ROUTE,403),(BOOTSTRAP_ROUTE,200)])
            self.assertEqual(len(wire),7)
            self.assertEqual(host.pairing.snapshot().phones,(phone,))
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])

if __name__=="__main__":
    unittest.main()
