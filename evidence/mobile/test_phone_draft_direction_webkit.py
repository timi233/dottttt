"""First-party draft direction and actual caret hits on phone-sized WebKitGTK."""
from contextlib import ExitStack
from ctypes import CDLL, byref, c_int, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class DraftDirection(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_editing_edges_and_direction_update_before_sending(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _:200, answer=lambda _:"已收到"))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            b=fixture.TouchWindow(stack,self.cert)
            ui=Input(stack,b)
            bind(CDLL("libgtk-3.so.0"),"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
            b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","actual enrollment form")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","comparison")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","pair alone is not a send grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","actual sender")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.act("window.q=k=>document.querySelector('[data-el='+k+']');"
                  "window.write=t=>{q('draft').value=t;q('draft').dispatchEvent(new Event('input',{bubbles:true}))};")
            b.act("window.hits=[];document.addEventListener('mousedown',e=>hits.push([e.clientX,e.clientY,e.target.dataset.el]),true)")
            before=list(wire)
            for width, original, expected in ((320,"بوابة 17.","rtl"), (390,"站台 28.","ltr"),
                                              (390,"بوابة 39.","rtl")):
                b.size(width,568)
                b.act("write("+json.dumps(original)+");q('draft').scrollIntoView({block:'center'});q('draft').focus()")
                b.expect("q('draft').value==="+json.dumps(original)+"&&!q('send').disabled&&getComputedStyle(q('draft')).fontSize==='32px'","editable literal at actual 200% font size")
                self.assertEqual(ui.read("getComputedStyle(q('draft')).direction","input direction"),expected,
                                 "editing direction must follow this draft, not the surrounding Chinese controls")
                # Hit the left/right ends of line one using actual X11 pointer input.
                # Editing an RTL address puts the end on the left, not the right.
                x,y,tx,ty=c_int(),c_int(),c_int(),c_int()
                ui.position(b.window,byref(x),byref(y))
                self.assertTrue(ui.translate(b.view,b.window,0,0,byref(tx),byref(ty)))
                points=ui.read("""(()=>{const e=q('draft'),r=e.getBoundingClientRect(),s=getComputedStyle(e);
                  return [r.left+parseFloat(s.paddingLeft)+2,r.right-parseFloat(s.paddingRight)-2,
                    r.top+parseFloat(s.paddingTop)+parseFloat(s.fontSize)/2]})()""","real first line bounds")
                for dx,index in zip(points[:2],(len(original),0) if expected=="rtl" else (0,len(original))):
                    b.spin(.50); ui.click(x.value+tx.value+dx,y.value+ty.value+points[2]); b.spin(.3)
                    self.assertEqual(ui.read("[q('draft').selectionStart,q('draft').selectionEnd]","caret at hit"),
                                     [index,index], (width,original,points,ui.read("hits","hits"),x.value,y.value,tx.value,ty.value))
                self.assertEqual(wire,before)
                self.assertEqual(len(calls()),0)
                self.assertEqual(self.app.history(self.shared),[])
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==='已收到'","one explicit send")
            self.assertEqual([(r,s) for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[(SEND_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],
                             [('user',original),('assistant','已收到')])
            self.assertEqual(len(calls()),1)

if __name__=="__main__":
    unittest.main()
