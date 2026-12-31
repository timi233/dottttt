"""Locate invisible invalid text in a pasted phone draft without guessing or sending."""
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


class InvalidCharacter(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_user_can_correct_an_invisible_null_without_losing_the_other_text(self):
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
            b.act("""window.q=k=>document.querySelector('[data-el='+k+']');window.d=q('draft');
                window.write=t=>{d.value=t;d.dispatchEvent(new Event('input',{bubbles:true}))};
                window.before='交接𠮷：';window.after='，保留下一行\\n原编号 07。';
                window.bad=String.fromCharCode(0);window.raw=before+bad+'甲'+bad+after;""")
            ui = Input(stack,b)
            self.assertEqual(ui.read("before.length", "astral prefix in actual editor"),5)
            remove=ui.keysym(ui.d,0xff08)
            before_wire=list(wire)
            for width in (320,390):
                b.size(width,568)
                font_size(settings,32)
                b.act("write(raw);d.focus();d.setSelectionRange(0,2,'backward')")
                b.expect("q('send').disabled&&d.value===raw&&d.getAttribute('aria-invalid')==='true'",
                         "two invisible NULL characters are retained for correction, not sent")
                b.expect("q('selectInvalid')?.getClientRects().length&&q('selectInvalid').innerText.includes('无效字符')",
                         "locate an invisible invalid character in a real editable draft")
                b.expect("q('selectInvalid').getBoundingClientRect().height>=44&&"
                         "document.getElementById(q('selectInvalid').getAttribute('aria-controls'))===d",
                         "touch-sized correction control is associated with the current editor")
                b.act("d.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));"
                      "q('selectInvalid').click()")
                b.expect("q('selectInvalid').hidden&&d.selectionStart===0&&d.selectionEnd===2&&"
                         "d.selectionDirection==='backward'&&d.value===raw","never steal an IME selection")
                b.act("d.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
                for text, offset in (("raw",5),("before+'甲'+bad+after",6)):
                    b.activate("[data-el=selectInvalid]")
                    b.expect("document.activeElement===d&&d.value==="+text+
                             "&&d.selectionStart==="+str(offset)+"&&d.selectionEnd==="+str(offset+1)+
                             "&&d.value.slice(d.selectionStart,d.selectionEnd)===bad&&q('send').disabled",
                             "select only the next invisible offender, do not remove or replace anything")
                    self.assertTrue(ui.key(ui.d,remove,1,0) and ui.key(ui.d,remove,0,0))
                    ui.sync(ui.d,0)
                    b.expect("d.value.length===("+text+").length-1","one explicit user deletion")
                b.expect("d.value===before+'甲'+after&&!q('send').disabled&&q('selectInvalid').hidden&&"
                         "d.getAttribute('aria-invalid')==='false'","all legitimate punctuation, emoji and lines survive")
            self.assertEqual(wire,before_wire)
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])


if __name__ == "__main__":
    unittest.main()
