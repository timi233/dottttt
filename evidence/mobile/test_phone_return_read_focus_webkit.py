"""An old keyboard receipt check cannot reclaim focus after a real app switch."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER


class ReturnReadFocus(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_small_return(self):
        self.check_return(320, 568)

    def test_taller_return(self):
        self.check_return(390, 844)

    def check_return(self, width, height):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider('synthetic', port, enabled=True, timeout_seconds=12)))
            orig = host._server._emit
            entered, release = Event(), Event()
            stack.callback(release.set)
            wire = []
            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE,SEND_ROUTE, REPLY_ROUTE):
                    wire.append((route,reply.status,json.loads(body)))
                if route == SEND_ROUTE and reply.status == 200:
                    conn.sendall(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{')
                    return
                if route == REPLY_ROUTE and reply.status == 200 and not entered.is_set():
                    entered.set()
                    if not release.wait(8): return
                return orig(conn, route, reply, body)
            stack.enter_context(patch.object(host._server,'_emit',observe))
            b = fixture.TouchWindow(stack,self.cert)
            input_ = Input(stack,b)
            b.size(width,height)
            b.navigate(host.origin+'/mobile/pair/')
            b.expect("document.querySelector('#invite:not(:disabled)')","actual pairing")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","comparison")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no default SEND")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate('#connection-action')
            b.expect("!document.querySelector('[data-el=draft]').disabled","actual direct editor")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,'webkit_web_view_get_settings',c_void_p,c_void_p)(b.view)
            bind(wk,'webkit_settings_set_default_font_size',None,c_void_p,c_uint)(settings,32)
            b.act("window.q=k=>document.querySelector('[data-el='+k+']');q('draft').value='核对原会话的一条合成消息';"
                  "q('draft').dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("getComputedStyle(q('draft')).fontSize==='32px'","200% text")
            b.activate('[data-el=send]')
            b.expect("!q('check').hidden&&q('questionTitle').textContent==='送达情况未确认'","original receipt lost")
            start=len(wire)
            b.act("q('check').focus()"); b.enter()
            end=monotonic()+5
            while not entered.is_set() and monotonic()<end: b.spin(.025)
            self.assertTrue(entered.is_set(),"actual read receipt held")
            gtk=CDLL('libgtk-3.so.0')
            try:
                bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
                b.expect("document.hidden","actual WebKit background")
                bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
                bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
                b.expect("!document.hidden&&document.hasFocus()","actual returned window")
                b.act("window.scrollTo(0,0)")
                b.expect("scrollY<=1&&document.activeElement===document.body","returned to connection overview")
            finally:
                release.set()
            b.expect("!q('check').hidden&&document.querySelector('#connection-title').textContent==='暂未取回回复'",
                     "interrupted read no longer owns the view")
            seen=input_.read("[document.activeElement===document.body,Math.round(scrollY),q('reply').textContent]",'returned focus and scroll')
            self.assertEqual(seen,[True,0,''],"pre-background key action unexpectedly refocused the check button")
            self.assertEqual([r for r,_,_ in wire[start:]],[REPLY_ROUTE],"no read or retransmit on return")
            # A *new* explicit keyboard action still gets useful focus after the exact response.
            b.act("q('check').focus()"); b.enter()
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&document.activeElement===q('replyTitle')",
                     "fresh explicit receipt check resumes keyboard reading")
            self.assertEqual([r for r,_,_ in wire[start:]],[REPLY_ROUTE,BOOTSTRAP_ROUTE,REPLY_ROUTE])
            turns=[(r,body) for r,_,body in wire if r in (REPLY_ROUTE,SEND_ROUTE)]
            self.assertEqual([r for r,_ in turns],[SEND_ROUTE,REPLY_ROUTE,REPLY_ROUTE])
            self.assertEqual({(d['operation_id'],d['thread_id'],d['prompt']) for _,d in turns},
                             {(turns[0][1]['operation_id'],self.shared,'核对原会话的一条合成消息')})
            self.assertEqual(len(calls()),1)
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],
                             [('user','核对原会话的一条合成消息'),('assistant',_ANSWER)])

if __name__=='__main__':
    unittest.main()
