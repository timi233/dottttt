"""Select only the over-budget tail of a pasted, unsent follow-up on a small phone.

Real, isolated WebKitGTK; synthetic loopback response and explicit first turn.
No model inference, actual handset, downloads or external services.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class ExcessSelection(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_oversize_paste_can_select_exact_excess_without_changing_it(self):
        answer, prompt = "先整理资料，然后再确认。", "安排合成事项"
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
            b = KeyboardPhone(stack, self.cert)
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
                  "window.type=t=>{q('draft').value=t;q('draft').dispatchEvent(new Event('input',{bubbles:true}))};"
                  "type(" + json.dumps(prompt) + ")")
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent===" + json.dumps(answer), "exact first reply")
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&q('previousReply').textContent===" + json.dumps(answer),
                     "same-thread follow-up editor with local reference")
            device_input=Input(stack,b)
            gtk=CDLL("libgtk-3.so.0")
            bind(gtk,"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            # UTF-16 and Unicode scalar offsets differ. The same tail text also
            # occurs much earlier, and the last allowed character is an emoji.
            b.act("window.tail='行末🪷';window.prefix=tail+'注'.repeat(7996)+'🪷';"
                  "window.full=prefix+tail;")
            wire_before=list(wire)
            for width,height in ((320,568),(390,844)):
                b.size(width,height)
                b.act("type(full);q('draft').focus();q('draft').setSelectionRange(1,1)")
                b.expect("getComputedStyle(q('draft')).fontSize==='32px'&&q('trimNote').textContent.includes('3 字')&&"
                         "q('send').disabled&&q('previousReply').textContent===" + json.dumps(answer),
                         "real unsent follow-up is over-budget by three scalars and retains the prior reply")
                b.act("q('draft').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));"
                      "q('selectExcess').click()")
                b.expect("q('selectExcess').hidden&&q('draft').selectionStart===1&&q('draft').selectionEnd===1&&"
                         "q('draft').value===full&&q('send').disabled","do not change IME selection")
                b.act("q('draft').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
                b.expect("!q('selectExcess').hidden&&document.getElementById(q('selectExcess').getAttribute('aria-controls'))===q('draft')",
                         "correction returns only after IME commits")
                b.tab()
                active=device_input.read("document.activeElement.dataset.el||document.activeElement.tagName","next focus")
                self.assertEqual(active,'selectExcess',f"{width}px: next action from the oversize editor is {active}, not correction")
                b.reachable("[data-el=selectExcess]")
                if width==320:
                    device_input.phone("[data-el=selectExcess]")
                else:
                    b.enter()
                b.expect("document.activeElement===q('draft')&&q('draft').value===full&&"
                         "q('draft').selectionStart===prefix.length&&q('draft').selectionEnd===full.length&&"
                         "q('draft').value.slice(q('draft').selectionStart,q('draft').selectionEnd)===tail&&"
                         "q('draft').scrollTop+q('draft').clientHeight>=q('draft').scrollHeight-2&&q('send').disabled","select exactly the over-budget span, without changing the message")
                # The helper only selects. The user's own Backspace modifies the draft.
                code=device_input.keysym(device_input.d,0xff08)
                self.assertTrue(device_input.key(device_input.d,code,1,0) and device_input.key(device_input.d,code,0,0))
                device_input.sync(device_input.d,0)
                b.expect("q('draft').value===prefix&&!q('send').disabled&&q('selectExcess').hidden&&"
                         "q('trimNote').hidden&&q('draft').selectionStart===prefix.length&&"
                         "q('draft').selectionEnd===prefix.length","user correction retains all 8000 accepted scalars")
                self.assertEqual(wire,wire_before)
            # The limit counts Unicode scalar values, but a real keyboard's
            # deletion must not split a multi-scalar flag / decomposed accent.
            for head, cluster in (("标"*7999, "🇨🇳"), ("标"*7999, "e\u0301"), ("标"*7998, "👩‍🔬")):
                with self.subTest(cluster=cluster):
                    b.act("window.okHead=" + json.dumps(head) + ";window.cluster=" + json.dumps(cluster) +
                          ";type(okHead+cluster);q('draft').focus()")
                    b.expect("!q('selectExcess').hidden && q('send').disabled","over-budget compound character")
                    b.expect("q('selectExcess').textContent.includes('完整组合字符') && "
                             "q('trimNote').textContent.includes('共 '+[...cluster].length+' 字') && "
                             "q('draft').value===okHead+cluster", "tell the user the full selection before acting")
                    b.activate("[data-el=selectExcess]")
                    selected = device_input.read("q('draft').value.slice(q('draft').selectionStart,q('draft').selectionEnd)", "public selection")
                    key = device_input.keysym(device_input.d,0xff08)
                    self.assertTrue(device_input.key(device_input.d,key,1,0) and device_input.key(device_input.d,key,0,0))
                    device_input.sync(device_input.d,0)
                    b.spin(.08)
                    remainder = device_input.read("q('draft').value.slice(okHead.length)", "actual native Backspace")
                    self.assertEqual([selected,remainder],[cluster,""],"do not leave a clipped display character")
                    b.expect("q('draft').value===okHead && !q('send').disabled","only user deletion changed the draft")
                    self.assertEqual(wire,wire_before)
            # The limit is 8000 characters, not 8000 UTF-16 code units.
            # A paste of supplementary ideographs needs the same actionable
            # correction as BMP Chinese text, at either ordinary phone width.
            for width,height in ((320,568),(390,844)):
                with self.subTest(supplementary_width=width):
                    b.size(width,height)
                    b.act("window.rare='𠮷'.repeat(8000);type(rare+'末');q('draft').focus()")
                    self.assertEqual(device_input.read("q('trimNote').textContent+'|'+q('selectExcess').hidden",
                                                       "visible excess action"), "还需删减 1 字。|false")
                    b.activate("[data-el=selectExcess]")
                    b.expect("q('draft').value===rare+'末'&&q('draft').selectionStart===16000&&"
                             "q('draft').selectionEnd===16001&&q('send').disabled", "only final scalar selected")
                    key = device_input.keysym(device_input.d,0xff08)
                    self.assertTrue(device_input.key(device_input.d,key,1,0) and device_input.key(device_input.d,key,0,0))
                    device_input.sync(device_input.d,0)
                    b.expect("q('draft').value===rare&&!q('send').disabled&&!q('count').hidden&&"
                             "q('count').textContent==='0 字可用'", "8000 supplementary ideographs survive unchanged")
                    self.assertEqual(wire,wire_before)
            # No selection guessed when the counter cannot verify an exact excess.
            b.act("type('注'.repeat(16001))")
            b.expect("q('send').disabled&&q('selectExcess').hidden","unmeasured draft is not given an exact selection")
            self.assertEqual(wire,wire_before)
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],[('user',prompt),('assistant',answer)])
            self.assertEqual(len(calls()),1)


if __name__ == '__main__':
    unittest.main()
