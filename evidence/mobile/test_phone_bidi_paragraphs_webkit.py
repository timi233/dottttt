"""Read each direction of a multilingual conversation in isolated WebKitGTK."""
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
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class ParagraphDirection(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_punctuation_stays_after_each_paragraph_number_in_its_own_direction(self):
        prompt = "Gate 17.\nبوابة 17."
        answer = "رصيف 28.\n站台 28."
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200, answer=lambda _: answer))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            orig, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return orig(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = fixture.TouchWindow(stack, self.cert)
            pointer = Input(stack,b)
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
            b.act("window.q=k=>document.querySelector('[data-el='+k+']');"
                  "q('draft').value=" + json.dumps(prompt) + ";q('draft').dispatchEvent(new Event('input',{bubbles:true}))")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(q('draft')).fontSize==='32px'", "genuine 200% font preference")
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent===" + json.dumps(answer), "received the full bilingual answer")
            before = list(wire)
            # Each sentence ends in a two-digit number and an ASCII period.
            # In an RTL paragraph the period follows the number on its left,
            # but the digits themselves must read left to right in both cases.
            inspect = """(el => {
                const n = el.firstChild, lines = n.data.split('\\n');
                const x = i => {const r = document.createRange(); r.setStart(n,i); r.setEnd(n,i+1);
                    const b = r.getBoundingClientRect(); return (b.left+b.right)/2};
                let offset=0;
                return lines.map(s=>{const i=offset+s.length-3; offset+=s.length+1;
                    return [x(i),x(i+1),x(i+2)]});
            })"""
            for width,size in ((320,32),(390,32),(320,16)):
                with self.subTest(width=width,size=size):
                    b.size(width,568)
                    bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,size)
                    b.expect(f"innerWidth==={width}&&getComputedStyle(q('reply')).fontSize==='{size}px'",
                             "actual narrow viewport and text preference")
                    for key, original, rtl in (("question",prompt,(False,True)),("reply",answer,(True,False))):
                        positions=pointer.read(inspect + "(q(" + json.dumps(key) + "))", "visible number and punctuation")
                        for (one,two,stop),is_rtl in zip(positions,rtl,strict=True):
                            self.assertLess(one,two,"mixed direction cannot reverse the two digits")
                            if is_rtl:
                                self.assertLess(stop,one, f"RTL period is on the wrong side of the number: {positions}")
                            else:
                                self.assertGreater(stop,two, f"LTR period is on the wrong side of the number: {positions}")
                        b.expect("q("+json.dumps(key)+").textContent==="+json.dumps(original),
                                 "display does not add invisible direction characters to source text")
                    b.expect("document.documentElement.scrollWidth<=innerWidth", "no horizontal page overflow")
                    self.assertEqual(wire,before)
            self.assertEqual([r for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE])
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],[('user',prompt),('assistant',answer)])
            self.assertEqual(len(calls()),1)


if __name__ == "__main__":
    unittest.main()
