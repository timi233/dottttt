"""First-party, synthetic IME events in real WebKit; no physical keyboard/device claim."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class CompositionBudget(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_uncommitted_replacement_does_not_show_stale_budget(self):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            b = fixture.TouchWindow(stack,self.cert)
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            font_size = bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)
            font_size(settings,16)
            b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')","pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","fixture comparison")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'","no implicit grant")
            device, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(device,confirmed=True))
            self.assertEqual(host.owner_controls.allow(device,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')","ordinary composer")
            ui = Input(stack,b)
            b.act("""window.q=k=>document.querySelector('[data-el='+k+']');
                window.d=q('draft');
                window.write=t=>{d.value=t;d.dispatchEvent(new Event('input',{bubbles:true}))};
                window.ime=t=>d.dispatchEvent(new CompositionEvent(t,{bubbles:true,data:'新'}));
                window.desc=()=>d.getAttribute('aria-describedby').split(/\\s+/)
                    .map(id=>document.getElementById(id)).filter(n=>n&&!n.hidden).map(n=>n.textContent);
                window.head='记'.repeat(7999);""")
            before = list(wire)
            for width in (320,390):
                b.size(width,568)
                font_size(settings,32)
                b.expect(f"innerWidth==={width}&&getComputedStyle(d).fontSize==='32px'","large text on narrow screen")
                for previous, pending, final in (("过长", "新", "0 字可用"), ("", "新旧", "还需删减 1 字。")):
                    with self.subTest(width=width, previous=previous):
                        b.act("write(head+"+json.dumps(previous)+");d.focus()")
                        if previous:
                            b.expect("desc().includes('还需删减 1 字。')","committed oversized draft")
                        else:
                            b.expect("desc().includes('1 字可用')","committed valid draft")
                        b.act("ime('compositionstart');d.value=head+"+json.dumps(pending)+";"
                              "d.setSelectionRange(7999,d.value.length,'backward');"
                              "d.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true,data:'新'}))")
                        actual=ui.read("[q('count').hidden,q('trimNote').hidden,q('selectExcess').hidden,"
                                       "d.getAttribute('aria-invalid'),desc()]", "visible and accessible pending budget")
                        try:
                            self.assertEqual(actual[:4], [True,True,True,'false'], f"stale budget/correction: {actual}")
                            self.assertFalse(any('字可用' in s or '删减' in s or '超过' in s for s in actual[4]),actual)
                            b.expect("document.activeElement===d&&d.value===head+"+json.dumps(pending)+
                                     "&&d.selectionStart===7999&&d.selectionEnd===d.value.length&&"
                                     "d.selectionDirection==='backward'&&q('send').disabled","candidate untouched")
                        finally:
                            b.act("ime('compositionend')")
                        b.expect("desc().includes("+json.dumps(final)+")&&q('send').disabled==="+
                                 ('false' if previous else 'true'),"recalculate only from the committed candidate")
                        self.assertEqual(wire,before)
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])


if __name__ == "__main__":
    unittest.main()
