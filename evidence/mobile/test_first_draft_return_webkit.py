"""Actual private WebKitGTK return/reopen before a direct page's first send.

Run in the isolated network/mount/display fixture only. The native GTK
window is hidden and shown, producing real document visibility events. All
pairing, authorizations, wire and history are genuine. No handset or model.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_void_p
import json
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch
from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER

class ReturnControl(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    def test_initial_draft_return(self):
        with ExitStack() as stack:
            other = self.app.new_thread("Unshared synthetic conversation")["id"]
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            emit, seen, lock = host._server._emit, [], Lock()
            drop, hold, entered, release = (Event() for _ in range(4))
            stack.callback(release.set)
            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    with lock:
                        seen.append((route, reply.status, json.loads(body)))
                if route == BOOTSTRAP_ROUTE and reply.status == 200:
                    if drop.is_set():
                        # The actual empty authorization request succeeded,
                        # but the browser cannot confirm its truncated receipt.
                        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                        return
                    if hold.is_set():
                        hold.clear()
                        entered.set()
                        if not release.wait(8):
                            raise AssertionError("held scope receipt not released")
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            def routes():
                with lock:
                    return [(route, status) for route, status, _ in seen]
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("(()=>{const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()})()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "compare")
            comp = host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comp.code), "comparison")
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'", "no grant")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled&&document.querySelector('[data-el=draft]').getClientRects().length", "initial editor")
            original = "Synthetic first unsent draft"
            edited = "Edited after explicit empty scope check"
            def establish_page():
                b.act("""window.q=name=>document.querySelector('[data-el='+name+']');
                         window.lifecycle=[];document.addEventListener('visibilitychange',()=>lifecycle.push(document.visibilityState));""")
            def edit(value):
                b.act("(()=>{const e=q('draft');e.focus();e.value="+json.dumps(value)+
                      ";e.dispatchEvent(new Event('input',{bubbles:true}));})()")
                b.expect("q('draft').value==="+json.dumps(value)+"&&!q('send').disabled", "exact editable draft")
            establish_page()
            edit(original)
            gtk = CDLL("libgtk-3.so.0")
            hide = bind(gtk, "gtk_widget_hide", None, c_void_p)
            show = bind(gtk, "gtk_widget_show_all", None, c_void_p)
            def leave():
                hide(b.window)
                b.expect("document.hidden&&lifecycle.at(-1)==='hidden'", "actual native window hidden")
            def enter():
                show(b.window)
                bind(gtk, "gtk_window_present", None, c_void_p)(b.window)
                b.expect("!document.hidden&&lifecycle.at(-1)==='visible'", "actual native window shown")
            def pending(value):
                b.expect("q('draft').value==="+json.dumps(value)+"&&!q('draft').disabled&&"
                         "q('state').textContent==='发送前核对'&&"
                         "document.querySelector('.mc-shell').dataset.phase==='scope_pending'&&"
                         "getComputedStyle(document.querySelector('.mc-light')).backgroundColor==='rgb(138, 88, 31)'&&"
                         "document.querySelector('#connection-title').textContent==='连接待重新核对'",
                         "backgrounded first-send proof advertised fresh readiness")

            before = routes()
            leave()
            enter()
            pending(original)
            self.assertEqual(routes(), before)  # No foreground preflight or polling.
            self.assertEqual(len(model()), 0)

            drop.set()
            b.activate("[data-el=send]")
            try:
                b.expect("q('draft').value==="+json.dumps(original)+"&&!q('send').disabled&&"
                         "document.querySelector('#connection-title').textContent==='消息没有发出'",
                         "failed empty preflight discarded the unsent draft")
                self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200)])
                self.assertEqual(self.app.history(self.shared),[])
                self.assertEqual(len(model()),0)
            finally:
                drop.clear()
            b.spin(.2)
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200)])
            edit(edited)
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER), "exact explicit edited reply")
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200),(BOOTSTRAP_ROUTE,200),
                                               (SEND_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual(len(model()),1)
            expected=[("user",edited),("assistant",_ANSWER)]
            self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)

            # Actual new document on the same private link: pairing stays
            # valid, but no prior question, reply, editor or operation returns.
            before = routes()
            b.navigate(host.origin+"/mobile/chat/")
            b.expect("typeof window.q==='undefined'&&document.querySelector('#connection-title')?.textContent==='已核对当前会话'&&"
                     "document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length",
                     "fresh private page reconnect")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            establish_page()
            b.expect("!q('draft').value&&!q('question').textContent&&!q('reply').textContent&&!q('previousReply').textContent",
                     "old content reappeared on new document")
            edit(original)
            before=routes()
            leave()
            self.assertTrue(host.owner_controls.revoke(phone,self.shared, confirmed=True))
            enter()
            pending(original)
            self.assertEqual(routes(),before)
            b.activate("[data-el=send]")
            b.expect("q('draft').disabled&&!q('draft').value&&!q('question').textContent&&"
                     "document.querySelector('#connection-title').textContent==='这条草稿没有发出'",
                     "revoked fresh first-draft proof admitted SEND")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,403)])

            # Initial scope response minted before another real background
            # interval must also be retired even if it arrives after return.
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            before=routes()
            hold.set()
            try:
                b.activate("#connection-action")
                deadline=monotonic()+5
                while not entered.is_set() and monotonic()<deadline:
                    b.spin(.025)
                self.assertTrue(entered.is_set())
                leave()
                self.assertTrue(host.owner_controls.revoke(phone,self.shared,confirmed=True))
                enter()
                release.set()
                pending("")
                self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            finally:
                release.set()
            edit("Another synthetic unsent draft")
            b.activate("[data-el=send]")
            b.expect("q('draft').disabled&&!q('draft').value&&document.querySelector('#connection-title').textContent==='这条草稿没有发出'",
                     "late initial approval permitted a stale SEND")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200),(BOOTSTRAP_ROUTE,403)])

            with lock:
                self.assertTrue(all(body=={} for route,_,body in seen if route==BOOTSTRAP_ROUTE))
                moves=[body for route,_,body in seen if route in (SEND_ROUTE,REPLY_ROUTE)]
            self.assertEqual(len(moves),2)
            self.assertTrue(all(body["thread_id"]==self.shared and body["prompt"]==edited for body in moves))
            self.assertEqual(moves[0]["operation_id"],moves[1]["operation_id"])
            self.assertEqual(len(model()),1)
            self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)
            self.assertEqual(self.app.history(other),[])
            print("ACTUAL_WEBKIT first-return: native hidden/visible, no automatic chat probe; offline preserved exact draft; explicit edit sent once; cold document empty; revoked/late proof checked before SEND.",flush=True)
if __name__ == "__main__":
    unittest.main()
