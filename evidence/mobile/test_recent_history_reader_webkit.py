"""Direct phone's explicit reader: disposable TLS/SQLite and actual WebKitGTK.
Not a physical Safari result. No customer data, external network or inference.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_void_p
import json
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, OFFLINE, ROOT
from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_host import _send, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


BOOT = "/api/mobile/history/bootstrap"
READ = "/api/mobile/history/read"
ITEM = "document.querySelector('#history-messages')"
ACTION = "document.querySelector('#history-action')"
STATUS = "document.querySelector('#history-status')"
DRAFT = "document.querySelector('[data-el=draft]')"
FIRST = "周二在门口碰面。\n<em>合成原文</em> 🌿"
DRAFT_TEXT = "这个草稿还没发"


class RecentHistoryPhone(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_explicit_disclosure_and_revoked_in_flight_body(self):
        other = self.app.new_thread('合成交接')['id']
        def save(t, text):
            receipt = AssistantAPI(self.app).handle("POST", ROOT + "/threads/" + t + "/turns",
                                                   {"id":str(uuid4()), "text":text})
            self.assertEqual(receipt["turn"]["state"], "complete")
        save(self.shared,FIRST); save(other,'另一个同名会话，永不显示。')
        before = [self.app.history(t) for t in (self.shared,other)]
        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _:200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,
                workbench=self.work,thread_id=self.shared,cert_file=self.cert,key_file=self.key,
                verify_private_directory=lambda _:True,enable_history_view=True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, requests, lock = host._server._emit, [], Lock()
            hold, entered, release = Event(),Event(),Event()
            stack.callback(release.set)
            def observe(conn, route, reply, body):
                with lock:
                    requests.append((route,reply.status))
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,'_emit',new=observe))
            # Hold the real, already-authorized wire reply after the server's
            # final check. No substitute response or changed payload. This
            # distinguishes client stale-response rejection from server refusal.
            def hold_delivery(conn, reply):
                if hold.is_set() and reply.status == 200 and b'"messages":' in reply.body and b'"history_scope":' in reply.body:
                    entered.set()
                    if not release.wait(8):
                        return
                return _send(conn,reply)
            stack.enter_context(patch('mobile_first_party_host._send',new=hold_delivery))
            def count(path):
                with lock: return sum(r[0]==path for r in requests)
            b = KeyboardPhone(stack,self.cert)
            b.size(320,568); b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pair ready")
            invitation = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invitation.secret)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length","pair review")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate('#redeem-action')
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "paired without grants")
            self.assertEqual(count(BOOT),0, "no history metadata or plaintext on page open")
            self.assertEqual(count(READ),0)
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            controls=host.history_controls
            def change(which):
                self.assertTrue(getattr(controls,which)(phone,confirmed=True,_shown=controls.snapshot(phone)))
            for width,height in ((320,568),(375,667),(390,844)):
                b.size(width,height);b.reachable('#history-action')
            b.activate('#history-action')
            b.expect(STATUS+".textContent.includes('未取得有效')&&"+ITEM+".hidden", "status alone can't read")
            self.assertEqual((count(BOOT),count(READ)),(1,0))

            change('grant')
            self.assertEqual(count(READ),0)
            b.activate('#history-action')
            b.expect(ITEM+".querySelector('p')?.textContent==="+json.dumps(FIRST)+"&&"+
                     ITEM+".querySelectorAll('p')[1]?.textContent==="+json.dumps(OFFLINE),
                     "real read-only scope independent of send")
            b.expect(ITEM+".querySelectorAll('p').length===2&&!"+ITEM+".querySelector('em')&&!"+
                     ITEM+".textContent.includes('另一个同名会话')","exact text, no markup or same-name leak")
            self.assertEqual(count(READ),1)
            b.act("window.firstNode="+ITEM+".firstChild")
            b.spin(2.35)
            b.expect(ITEM+".firstChild===firstNode","status poll replaced text node")
            self.assertEqual(count(READ),1,"metadata rechecks must not re-read any text")
            change('revoke')
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent", "existing display scrubbed after actual revocation")

            # New SEND scope and a draft are independent from READ. A delayed
            # valid body from an old frozen grant must not even briefly paint.
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate('#connection-action')
            b.expect(DRAFT+"&&!"+DRAFT+".disabled", "send scope ready")
            b.act("const e="+DRAFT+";e.focus();e.value="+json.dumps(DRAFT_TEXT)+
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));")
            change('grant'); hold.set()
            b.act("window.unexpectedPaint=false;window.spy=new MutationObserver(()=>{if ("+ITEM+
                  ".textContent)window.unexpectedPaint=true});spy.observe("+ITEM+
                  ",{childList:true,subtree:true,characterData:true})")
            b.activate('#history-action')
            deadline=monotonic()+3
            while not entered.is_set() and monotonic()<deadline:b.spin(.03)
            self.assertTrue(entered.is_set(),"actual HTTP READ didn't reach post-admission write boundary")
            try:
                change('revoke');change('grant')
                b.act(DRAFT+".focus()")
            finally:
                hold.clear();release.set()
            b.expect(STATUS+".textContent.includes('已变更')&&"+ITEM+".hidden", "old body failed final metadata check")
            b.expect("!unexpectedPaint&&document.activeElement==="+DRAFT+"&&"+DRAFT+".value==="+json.dumps(DRAFT_TEXT),
                     "stale reply leaked, damaged draft or stole its focus")
            self.assertEqual(count(READ),2)
            b.act('spy.disconnect();delete window.spy;delete window.firstNode')
            b.activate('#history-action')
            b.expect("!"+ITEM+".hidden", "replacement grant requires a fresh click")
            self.assertEqual(count(READ),3)
            gtk=CDLL('libgtk-3.so.0')
            bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
            b.expect("document.hidden&&"+ITEM+".hidden&&!"+ITEM+".textContent","background must clear text")
            bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
            bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
            b.expect("!document.hidden&&"+ITEM+".hidden&&"+DRAFT+".value==="+json.dumps(DRAFT_TEXT),
                     "resume must not redisclose or wipe draft")
            b.spin(2.05)
            self.assertEqual(count(READ),3)
            self.assertEqual((count(SEND_ROUTE),model()),(0,()))
            self.assertEqual([self.app.history(t) for t in (self.shared,other)],before)


if __name__=='__main__':
    unittest.main()
