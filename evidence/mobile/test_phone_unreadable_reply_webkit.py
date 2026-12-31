"""Distinguish a received reply with no visible text from a missing reply.

Real WebKitGTK and temporary local server/store; only synthetic turns.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider, _SYSTEM
from test_mobile_local_provider_composed import _synthetic_provider


class ReceivedWithoutGlyphs(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def exercise(self, invisible, width):
        prompt, follow = "合成测试：给我一个格式符。", "再给我一段可读文字。"
        visible = "👩\u200d🔬 核对 𠮷｜\u200fالعربية"
        with ExitStack() as stack:
            answers = iter((invisible, visible))
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200, answer=lambda _: next(answers)))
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
            b.size(width,568)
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
                  "window.write=t=>{q('draft').value=t;q('draft').dispatchEvent(new Event('input',{bubbles:true}))};"
                  "window.phase=()=>document.querySelector('.mc-shell').dataset.phase;write("+json.dumps(prompt)+")")
            b.activate("[data-el=send]")
            b.expect("!['ready','sending','checking'].includes(phase())","first submit/read finished")
            self.assertEqual([(x["role"],x["text"]) for x in self.app.history(self.shared)],
                             [("user",prompt),("assistant",invisible)],"computer retained the returned body, not a transport error")
            self.assertEqual(ui.read("phase()", "phone delivery result"), "done",
                             "computer already stored the reply; do not offer another read")
            self.assertEqual(ui.read("q('reply').textContent","unaltered reply bytes"),invisible)
            self.assertIn("无可见文字",ui.read("q('replyTitle').innerText","visible reply heading"),
                          "a blank-looking reply needs a visible explanation")
            b.expect("!q('again').hidden&&q('retry').hidden&&q('check').hidden&&document.documentElement.scrollWidth<=innerWidth",
                     "can continue without suggesting unnecessary replay")
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&!q('previous').hidden","same-thread current reference")
            before=list(wire)
            self.assertIn("无可见文字",ui.read("q('previousTitle').innerText","reference heading"))
            b.activate("[data-el=previousTitle]")
            b.expect("q('previous').open&&q('previousReply').textContent==="+json.dumps(invisible),"plain original, not the hint")
            self.assertEqual(wire,before,"no automatic retrieval on disclosure")
            b.activate("[data-el=returnToDraft]")
            b.act("write("+json.dumps(follow)+")")
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==="+json.dumps(visible),"legitimate mixed text renders verbatim")
            self.assertNotIn("无可见文字",ui.read("q('replyTitle').innerText","fresh readable reply title"))
            self.assertEqual([(route,status) for route,status in wire if route in (SEND_ROUTE,REPLY_ROUTE)],
                             [(SEND_ROUTE,200),(REPLY_ROUTE,200)]*2)
            self.assertEqual([(r["role"],r["text"]) for r in self.app.history(self.shared)],
                             [("user",prompt),("assistant",invisible),("user",follow),("assistant",visible)])
            self.assertEqual(len(calls()),2)
            self.assertEqual(calls()[1][1]["messages"],[{"role":"system","content":_SYSTEM},{"role":"user","content":follow}])

    def test_format_marks_report_received_but_no_visible_text(self):
        self.exercise("\u200b\u200d \u2060\ufe0f",320)

    def test_bom_only_reply_already_committed_is_not_an_interrupted_read(self):
        self.exercise("\ufeff",390)


if __name__=="__main__":
    unittest.main()
