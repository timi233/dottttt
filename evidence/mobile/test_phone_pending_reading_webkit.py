"""A delayed reply must not interrupt a phone reader who navigated while waiting."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_uint, c_void_p
import json
import unittest
from threading import Event
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class PendingReading(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_reading_connection_status_while_waiting_keeps_the_reading_position(self):
        # Many visible lines at 200% text; no real user or model content.
        answer = "\n".join(f"第 {n} 段｜合成路线：步行到下一个站点。" for n in range(1, 53))
        prompt = "\n".join(f"合成路线 {n}：先核对这个站点。" for n in range(1, 14))
        ready = Event()
        def stub_response(_):
            return 200 if ready.wait(8) else 503
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(stub_response, answer=lambda _: answer))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            orig, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return orig(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            stack.callback(ready.set)
            b = fixture.TouchWindow(stack, self.cert)
            pointer = Input(stack,b)
            bind(CDLL("libgtk-3.so.0"),"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')", "actual pair entry")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value=" + json.dumps(invite.secret) +
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden", "comparison")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "pair alone cannot send")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')", "actual composer")
            b.act("window.q=k=>document.querySelector('[data-el='+k+']')")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(q('draft')).fontSize==='32px'", "genuine 200% font preference")
            for width in (320,390):
                b.size(width,568)
                if width==390:
                    b.activate("[data-el=again]")
                    b.expect("!q('draft').disabled","explicit next turn")
                ready.clear()
                question=prompt+str(width)
                b.act("q('draft').value="+json.dumps(question)+";q('draft').dispatchEvent(new Event('input',{bubbles:true}));q('draft').focus()")
                b.expect("q('draft').value==="+json.dumps(question)+"&&getComputedStyle(q('draft')).fontSize==='32px'","unsent exact draft at 200%")
                b.enter(ctrl=True)
                try:
                    b.expect("document.querySelector('.mc-shell').dataset.phase==='sending'&&q('draft').disabled&&q('question').textContent==="+json.dumps(question),"single pending keyboard send and visible pending text")
                    # Read the connection status at the beginning of the document, without
                    # moving DOM focus or clicking a second button during the pending call.
                    before=list(wire)
                    if width==320:
                        end=pointer.keysym(pointer.d,0xff57)
                        self.assertTrue(pointer.key(pointer.d,end,1,0) and pointer.key(pointer.d,end,0,0))
                        pointer.sync(pointer.d,0)
                        b.expect("scrollY>5","physical End reached the lower pending status")
                        home=pointer.keysym(pointer.d,0xff50)
                        self.assertTrue(pointer.key(pointer.d,home,1,0) and pointer.key(pointer.d,home,0,0))
                    else:
                        self.assertTrue(pointer.move(pointer.d,-1,155,250,0))
                        def wheel(button):
                            for _ in range(10):
                                self.assertTrue(pointer.button(pointer.d,button,1,0) and pointer.button(pointer.d,button,0,0))
                            pointer.sync(pointer.d,0)
                        # Start away from the top, as a reader who has already
                        # opened the pending status; use an actual wheel to go back.
                        b.act("window.scrollTo(0,180)")
                        b.expect("scrollY>100","positioned below the connection status")
                        wheel(4)
                        b.spin(.5)
                    pointer.sync(pointer.d,0)
                    b.expect("scrollY<=1&&document.querySelector('#connection-title').getBoundingClientRect().top>=0",f"{width}px reader returned to the connection status")
                    self.assertEqual(wire,before,"only the reader moved")
                finally:
                    ready.set()
                b.expect("q('reply').textContent==="+json.dumps(answer)+"&&!q('again').hidden","exact long reply rendered")
                actual=pointer.read("[Math.round(scrollY),document.activeElement.dataset.el||'',Math.round(document.querySelector('#connection-title').getBoundingClientRect().bottom)]","reading position after reply")
                self.assertLessEqual(actual[0],1,f"{width}px: the delayed reply took focus/scroll from the connection status: {actual}")
                self.assertNotEqual(actual[1],"replyTitle")
                self.assertGreater(actual[2],0)
                self.assertEqual([r for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE]*(1 if width==320 else 2))
            # Without a subsequent reading gesture, normal keyboard delivery
            # must still bring the reply heading into focus as originally intended.
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled","final explicit new message")
            b.act("q('draft').value='第三条合成校验';q('draft').dispatchEvent(new Event('input',{bubbles:true}));q('draft').focus()")
            b.enter(ctrl=True)
            b.expect("document.activeElement===q('replyTitle')&&q('reply').textContent==="+json.dumps(answer),"no input: default focus restored")
            self.assertEqual([r for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE]*3)
            self.assertEqual(len(calls()),3)

if __name__ == '__main__':
    unittest.main()
