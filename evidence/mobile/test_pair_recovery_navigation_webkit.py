"""Real private WebKit/TLS pairing: useful next action after lost redeem receipt.

A fixed synthetic provider is never called. Only the ordinary page and real
local pairing/permission records are used; no physical handset or public host.
"""
from contextlib import ExitStack
from email.utils import formatdate
import json
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_readonly_protocol import CLAIM_ROUTE, CLEAR_INVALID_ROUTE, REDEEM_ROUTE
from test_mobile_local_provider_composed import _synthetic_provider


class PairRecoveryNavigation(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_received_cookie_but_lost_body_prefers_existing_continuation(self):
        self.check_unknown_redeem(cookie_delivered=True)

    def test_no_cookie_delivered_requires_pairing_without_replay_or_focus_theft(self):
        self.check_unknown_redeem(cookie_delivered=False)

    def test_restored_page_after_lost_body_keeps_existing_continuation_first(self):
        self.check_unknown_redeem(cookie_delivered=True, restore="after")

    def test_restored_page_during_redeem_never_replays_or_assumes_authority(self):
        self.check_unknown_redeem(cookie_delivered=False, restore="during")

    def test_normal_pairing_still_opens_chat_without_any_conversation_grant(self):
        with ExitStack() as stack:
            port,model=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,
                workbench=self.work,thread_id=self.shared,cert_file=self.cert,key_file=self.key,
                verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            original,wire=host._server._emit,[]
            def emit(conn,route,reply,body):
                if route in (CLAIM_ROUTE,REDEEM_ROUTE,BOOTSTRAP_ROUTE,SEND_ROUTE,REPLY_ROUTE):
                    wire.append((route,reply.status))
                return original(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",emit))
            b=fixture.TouchWindow(stack,self.cert);b.size(390,844)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length&&"
                     "document.querySelector('.pair-footer #open-chat').textContent==='已经配对？打开续聊'",
                     "normal invitation no longer has its original navigation")
            offer=host.pairing.new_invitation(confirmed=True)
            b.act("const i=document.querySelector('#invite');i.value="+json.dumps(offer.secret)+
                  ";i.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden&&document.activeElement.id==='compare-title'",
                     "normal keyboard path did not advance to comparison")
            comparison=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comparison,comparison.code))
            b.activate("#redeem-action")
            b.expect("location.pathname==='/mobile/chat/'&&document.querySelector('#connection-title').textContent==='未获得续聊权限'&&"
                     "document.querySelector('[data-el=draft]').disabled",
                     "confirmed receipt did not navigate or pairing granted chat implicitly")
            self.assertEqual(wire,[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200),(BOOTSTRAP_ROUTE,403)])
            self.assertEqual(len(host.pairing.snapshot().phones),1)
            self.assertEqual(model(),())
            self.assertEqual(self.app.history(self.shared),[])
            print("ACTUAL_WEBKIT_PAIR_NORMAL exact_successful_redeem=1 direct_chat_without_grant=1 no_send=1",flush=True)

    def test_pairing_receipts_preserve_help_until_explicit_retry(self):
        # The help link remains interactive during pairing: a late response
        # must not move a reader back into a text field or another action.
        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            original, wire, gates = host._server._emit, [], {}
            def emit(conn, route, reply, body):
                if route in (CLAIM_ROUTE, CLEAR_INVALID_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE,
                             SEND_ROUTE, REPLY_ROUTE):
                    wire.append((route, reply.status))
                gate = gates.get((route, reply.status))
                if gate:
                    entered, release = gate
                    entered.set()
                    if not release.wait(10):
                        raise AssertionError("pair receipt was never released")
                return original(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", emit))
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair ready")
            def review_help_during(route, status, action, done):
                entered, release = Event(), Event()
                gates[(route, status)] = entered, release
                try:
                    action()
                    deadline = monotonic() + 5
                    while not entered.is_set() and monotonic() < deadline:
                        b.spin(.025)
                    self.assertTrue(entered.is_set(), "expected real pairing status")
                    b.act("{const h=document.querySelector('.pair-footer summary');"
                          "if(!h.parentElement.open)h.click();h.focus()}")
                    at_help = "document.activeElement===document.querySelector('.pair-footer summary')"
                    b.expect(at_help, "reader did not reach help")
                    release.set()
                    b.expect(done, "receipt not applied")
                    b.expect(at_help + "&&document.querySelector('.pair-footer details').open",
                             "late pairing receipt stole the reader's place in help")
                finally:
                    release.set()
                    del gates[(route, status)]
            def submit(secret):
                b.act("{const i=document.querySelector('#invite');i.focus();i.value=" +
                      json.dumps(secret) + ";i.form.requestSubmit()}")
            review_help_during(CLAIM_ROUTE, 403, lambda: submit("A" * 43),
                               "!document.querySelector('#clear-invalid-action').hidden")
            review_help_during(CLEAR_INVALID_ROUTE, 403, lambda: b.activate("#clear-invalid-action"),
                               "document.querySelector('#pair-status').textContent.includes('没有清除')")
            invite = host.pairing.new_invitation(confirmed=True)
            review_help_during(CLAIM_ROUTE, 200, lambda: submit(invite.secret),
                               "!document.querySelector('#compare-step').hidden")
            compare = host.pairing.snapshot().comparison
            review_help_during(REDEEM_ROUTE, 403, lambda: b.activate("#redeem-action"),
                               "document.querySelector('#pair-status').textContent.includes('还不能完成配对')")
            b.expect("document.querySelector('#comparison-code').textContent===" + json.dumps(compare.code),
                     "denied redeem discarded comparison before explicit retry")
            self.assertFalse(host.pairing.snapshot().phones)
            self.assertEqual(wire, [(CLAIM_ROUTE, 403), (CLEAR_INVALID_ROUTE, 403),
                                    (CLAIM_ROUTE, 200), (REDEEM_ROUTE, 403)])
            self.assertTrue(host.pairing.approve(compare, compare.code))
            b.activate("#redeem-action")
            b.expect("location.pathname==='/mobile/chat/'&&"
                     "document.querySelector('#connection-title').textContent==='未获得续聊权限'&&"
                     "document.querySelector('[data-el=draft]').disabled", "approved explicit retry")
            self.assertEqual(wire, [(CLAIM_ROUTE, 403), (CLEAR_INVALID_ROUTE, 403), (CLAIM_ROUTE, 200),
                                    (REDEEM_ROUTE, 403), (REDEEM_ROUTE, 200), (BOOTSTRAP_ROUTE, 403)])
            self.assertEqual(len(host.pairing.snapshot().phones), 1)
            self.assertEqual((model(), self.app.history(self.shared)), ((), []))

    def check_unknown_redeem(self, *, cookie_delivered, restore=None):
        def restore_page(browser):
            # Exercise the shipped lifecycle handlers on an actual WebKit page;
            # a physical iPhone/cache admission is not part of this fixture.
            browser.act("dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
            browser.expect("document.querySelector('#invite').disabled&&"
                           "document.querySelector('#comparison-code').textContent===''",
                           "pagehide retained a live pairing control or comparison")
            browser.act("dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")

        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            original, wire, lock = host._server._emit, [], Lock()
            entered, release = Event(), Event()
            stack.callback(release.set)

            def emit(conn, route, reply, body):
                if route in (CLAIM_ROUTE, REDEEM_ROUTE, BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    with lock:
                        wire.append((route, reply.status, json.loads(body)))
                if route == REDEEM_ROUTE and reply.status == 200:
                    self.assertEqual(len([v for k,v in reply.headers if k.lower()=="set-cookie"]),1)
                    entered.set()
                    if not release.wait(12):
                        raise AssertionError("held successful redeem not released")
                    if cookie_delivered:
                        # Keep the server's actual committed session cookie,
                        # status, original content length, and every header.
                        # Only the JSON body is truncated by a lost connection.
                        pairs=(("Connection","close"),("Date",formatdate(usegmt=True)))+reply.headers
                        head="HTTP/1.1 200 OK\r\n"+"".join(f"{k}: {v}\r\n" for k,v in pairs)+"\r\n"
                        conn.sendall(head.encode("ascii")+reply.body[:1])
                    # Otherwise lose the complete HTTP receipt, including
                    # cookie. The owner record may still exist, but this
                    # browser has no authority. No automatic replay.
                    return
                return original(conn, route, reply, body)

            stack.enter_context(patch.object(host._server,"_emit",emit))
            def routes():
                with lock:
                    return [(r,s) for r,s,_ in wire]
            b=fixture.TouchWindow(stack,self.cert)
            b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","ordinary invitation ready")
            if restore:
                restore_page(b)
                b.expect("document.querySelector('.pair-footer #open-chat')&&document.querySelector('#invite:not(:disabled)')",
                         "unattempted invitation restore should not imply an unknown redemption")
                from mobile_pairing_dialog import MobilePairingDialog
                import gc
                import tkinter as tk
                root = tk.Tk()
                stack.callback(gc.collect)
                stack.callback(root.destroy)
                panel = MobilePairingDialog(root, host.pairing)
                stack.callback(panel.destroy)
                root.update()
                with patch("mobile_pairing_dialog.messagebox.askyesno", return_value=True):
                    panel._invite_button.invoke()
                secret = panel._invite_secret.get()
            else:
                secret=host.pairing.new_invitation(confirmed=True).secret
            b.act("const el=document.querySelector('#invite');el.value="+json.dumps(secret)+
                  ";el.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length","comparison")
            compare=host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(compare.code),"exact comparison")
            if restore:
                panel._refresh()
                panel._phone_code.set(compare.code)
                panel._approve_button.invoke()
                root.update()
                self.assertTrue(panel._withdraw_button.winfo_ismapped())
            else:
                self.assertTrue(host.pairing.approve(compare,compare.code))
            b.activate("#redeem-action")
            deadline=monotonic()+5
            while not entered.is_set() and monotonic()<deadline:b.spin(.025)
            self.assertTrue(entered.is_set(),"real accepted redeem did not reach wire")
            phone,=host.pairing.snapshot().phones
            self.assertEqual(routes(),[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200)])
            # Desktop permission is still granted separately, not by pairing
            # or by the browser recovery affordance.
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            if not cookie_delivered and not restore:
                # An unrelated user focus must not be redirected when the
                # late response arrives.
                b.act("document.querySelector('.pair-footer summary').focus()")
                b.expect("document.activeElement===document.querySelector('.pair-footer summary')","unrelated focus")
            if restore == "during":
                restore_page(b)
            release.set()
            if restore == "after":
                b.expect("document.querySelector('.pair-card #open-chat')&&"
                         "document.querySelector('#pair-status').textContent.includes('未能确认配对结果')",
                         "expected the initial lost-receipt navigation before cache return")
                restore_page(b)
            b.expect("location.pathname==='/mobile/pair/'&&document.querySelector('#pair-status').textContent.includes('未能确认配对结果')&&"
                     "document.querySelector('#compare-step').hidden&&document.querySelector('#comparison-code').textContent===''&&"
                     "document.querySelector('#invite').value===''",
                     "unknown redemption did not preserve recovery with secrets cleared")
            if restore:
                self.assertEqual(routes(), [(CLAIM_ROUTE,200), (REDEEM_ROUTE,200)])
                b.expect("localStorage.length===0 && sessionStorage.length===0 && history.state===null && "
                         "document.cookie==='' && location.search==='' && location.hash===''",
                         "pairing restore retained browser-visible state")
            if cookie_delivered and not restore:
                try:
                    b.expect("document.activeElement.matches('a[href=\"/mobile/chat/\"]')&&"
                             "document.activeElement.closest('.pair-card')&&document.activeElement.textContent.includes('续聊')",
                             "unknown pairing must prefer checking the existing continuation, not another invitation")
                except AssertionError:
                    b.expect("document.activeElement.id==='invite'&&"
                             "document.querySelector('.pair-footer a[href=\"/mobile/chat/\"]')",
                             "baseline redirected keyboard to the new invitation")
                    self.assertEqual(routes(),[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200)])
                    print("ACTUAL_BASELINE_PAIR_UNKNOWN paired_owner=1 credential_cleared=1 focus_wrong_new_invite=1 existing_chat_link_footer=1 no_auto_boot=1",flush=True)
                    raise
            elif not restore:
                b.expect("document.activeElement===document.querySelector('.pair-footer summary')",
                         "late unknown redeem stole the user's unrelated focus")
            b.expect("document.querySelector('.pair-card a[href=\"/mobile/chat/\"]').getBoundingClientRect().height>=44&&"
                     "document.querySelector('.pair-card a[href=\"/mobile/chat/\"]').getBoundingClientRect().top<document.querySelector('#invite').getBoundingClientRect().top&&"
                     "document.querySelector('#invite:not(:disabled)')",
                     "existing continuation not prior to optional new invite")
            # The same existing primary link remains reachable at mobile
            # and wider desktop dimensions without a duplicate control.
            for w,h in ((320,568),(375,667),(800,640)):
                b.size(w,h)
                b.expect("document.querySelectorAll('a[href=\"/mobile/chat/\"]').length===1&&"
                         "document.querySelector('#open-chat').getBoundingClientRect().height>=44&&"
                         "document.querySelector('#open-chat').getBoundingClientRect().width<=innerWidth&&"
                         "document.querySelector('#open-chat').getBoundingClientRect().top<document.querySelector('#invite').getBoundingClientRect().top",
                         "responsive recovery navigation duplicated or clipped")
            self.assertEqual(routes(),[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200)]) # No auto BOOT or replay.
            b.activate('.pair-card a[href="/mobile/chat/"]')
            expected="已核对当前会话" if cookie_delivered else "未获得续聊权限"
            b.expect("location.pathname==='/mobile/chat/'&&document.querySelector('#connection-title').textContent==="+json.dumps(expected)+
                     "&&document.querySelector('[data-el=draft]').disabled==="+str(not cookie_delivered).lower(),
                     "explicit continuation failed to honor actual session authority")
            self.assertEqual(routes(),[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200),(BOOTSTRAP_ROUTE,200 if cookie_delivered else 403)])
            with lock:
                self.assertEqual(wire[-1][2],{})
            if not cookie_delivered:
                b.activate("#connection-pair")
                b.expect("location.pathname==='/mobile/pair/'&&document.querySelector('#invite:not(:disabled)')?.getClientRects().length&&"
                         "document.querySelector('.pair-footer a[href=\"/mobile/chat/\"]')",
                         "explicit new-invitation route no longer reachable")
                self.assertEqual(routes(),[(CLAIM_ROUTE,200),(REDEEM_ROUTE,200),(BOOTSTRAP_ROUTE,403)])
            self.assertEqual(len(host.pairing.snapshot().phones),1)
            self.assertEqual(model(),())
            self.assertEqual(self.app.history(self.shared),[])
            print(f"ACTUAL_WEBKIT_PAIR_RECOVERY cookie_delivered={int(cookie_delivered)} restore={restore or 'none'} single_claim=1 single_redeem=1 no_automatic_probe=1 explicit_empty_boot={200 if cookie_delivered else 403} no_send=1 owner_isolation=1",flush=True)


if __name__=="__main__":
    unittest.main()
