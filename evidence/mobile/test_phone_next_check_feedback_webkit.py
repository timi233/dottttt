"""Check the next-turn action at the bottom of a long direct reply (WebKitGTK, not Safari)."""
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
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class NextCheckFeedback(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_return_to_long_reply(self):
        self.exercise(320,568,True)

    def test_offline_at_long_reply(self):
        self.exercise(390,844,False)

    def exercise(self, width, height, background):
        answer = "\n".join(f"合成路线 {i}：在站点核对下一段。" for i in range(55))
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _:200, answer=lambda _:answer))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            hold, entered, release = Event(),Event(),Event()
            stack.callback(release.set)
            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    wire.append((route,json.loads(body)))
                if hold.is_set() and route==BOOTSTRAP_ROUTE and reply.status==200:
                    hold.clear(); entered.set()
                    if not release.wait(7): return
                    if not background:
                        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                        return
                return emit(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            b=fixture.TouchWindow(stack,self.cert)
            driver=Input(stack,b)
            b.size(width,height); b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair entry")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","comparison")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no implicit SEND")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","ordinary editor")
            settings=bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.act("window.q=k=>document.querySelector('[data-el='+k+']');"
                  "q('draft').value='合成路线';q('draft').dispatchEvent(new Event('input',{bubbles:true}));q('send').click()")
            b.expect("q('reply').textContent==="+json.dumps(answer),"genuine first reply")
            b.act("q('again').scrollIntoView({block:'center'});q('again').focus()")
            b.expect("document.querySelector('#connection-detail').getBoundingClientRect().bottom < -innerHeight*2 && "
                     "q('again').getBoundingClientRect().top>0 && q('again').getBoundingClientRect().bottom<innerHeight",
                     "user at the continuation action, far below the page status")
            mark=len(wire); hold.set(); b.enter()
            try:
                b.expect("q('again').disabled && document.querySelector('#connection-title').textContent==='正在核对能否继续'","metadata check started")
                until=monotonic()+3
                while not entered.is_set() and monotonic()<until:
                    b.spin(.025)
                self.assertTrue(entered.is_set(),"one actual empty scope check reached the TLS service")
                if background:
                    gtk=CDLL('libgtk-3.so.0')
                    bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
                    b.expect("document.hidden","actual background")
                    bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
                    bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
                    b.expect("!document.hidden && document.hasFocus()","returned to reply")
            finally:
                release.set()
            title='返回后请重新核对' if background else '暂时无法核对续聊权限'
            b.expect("!q('again').disabled && document.querySelector('#connection-title').textContent==="+json.dumps(title),"known outcome")
            feedback=driver.read("""(()=>{const button=q('again'),box=q('actions'),top=document.querySelector('#connection-title');
                return [box.innerText,Math.round(top.getBoundingClientRect().bottom),
                    Math.round(button.getBoundingClientRect().bottom),Math.round(innerHeight)]})()""","locally visible outcome")
            self.assertLess(feedback[1],0,feedback)
            self.assertIn(title,feedback[0],f"check result missing at user's continuation action: {feedback!r}")
            b.expect("""(()=>{const a=q('again'),n=document.getElementById(a.getAttribute('aria-describedby'));
                if(!n||!q('actions').contains(n))return false;
                const r=n.getBoundingClientRect(),b=a.getBoundingClientRect();
                return n.innerText.includes('继续提问') && r.bottom>0 && r.top<innerHeight &&
                    b.bottom>0&&b.top<innerHeight&&document.documentElement.scrollWidth<=innerWidth;
            })()""","inline reason and manual next step are visible together and describe the same control")
            self.assertEqual(wire[mark:],[(BOOTSTRAP_ROUTE,{})])
            b.expect("q('draft').disabled&&q('reply').textContent==="+json.dumps(answer),"answer preserved; no new editor before valid grant")
            b.activate('[data-el=again]')
            b.expect("!q('draft').disabled && !q('again').getAttribute('aria-describedby')","only explicit retry opens the editor and clears stale feedback")
            b.act("q('draft').value='下一条未发送';q('draft').dispatchEvent(new Event('input',{bubbles:true}))")
            self.assertEqual(wire[mark:],[(BOOTSTRAP_ROUTE,{})]*2)
            self.assertEqual(len(calls()),1)
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],[('user','合成路线'),('assistant',answer)])


if __name__ == '__main__': unittest.main()
