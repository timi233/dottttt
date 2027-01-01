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
            # A pasted document may be many screens long. Finding its first
            # invalid character must reveal that position, not just choose an
            # invisible range while leaving the editor scrolled elsewhere.
            for width in (320,390):
                b.size(width,568)
                for at_end in (True,False):
                    b.act("window.block=('较长的合成交接行。'+'\\n').repeat(80);"+
                          ("write(block+bad+'终');d.focus();d.setSelectionRange(0,0);d.scrollTop=0" if at_end
                           else "write('首'+bad+'\\n'+block);d.focus();d.setSelectionRange(d.value.length,d.value.length);d.scrollTop=d.scrollHeight"))
                    b.activate("[data-el=selectInvalid]")
                    pos=ui.read("[d.scrollTop,d.scrollHeight,d.clientHeight,d.selectionStart,d.value.indexOf(bad)]",
                                "actual editor viewport after finding first invalid character")
                    self.assertEqual(pos[3],pos[4])
                    self.assertGreater(pos[1],5*pos[2])
                    self.assertTrue(pos[0]+pos[2]>=pos[1]-2 if at_end else pos[0]<=2,
                                    f"offscreen selection is not a visible correction: {pos}, at_end={at_end}")
                # One physical line, wrapped across many rows: a source line
                # number or a UTF-16 offset is not a viewport coordinate.
                b.act("window.half='甲𠮷'.repeat(220);window.soft=half+bad+half;write(soft);"
                      "d.focus();d.setSelectionRange(0,0);d.scrollTop=0")
                b.activate("[data-el=selectInvalid]")
                b.expect("d.scrollHeight>10*d.clientHeight&&d.scrollTop<d.scrollHeight/2&&"
                         "d.scrollTop+d.clientHeight>d.scrollHeight/2&&document.activeElement===d&&"
                         "d.value===soft&&d.selectionStart===half.length&&d.selectionEnd===half.length+1&&"
                         "q('send').disabled&&document.querySelectorAll('textarea').length===1",
                         "middle soft-wrapped offender visible; no copied editor, text change, or send")
                self.assertTrue(ui.key(ui.d,remove,1,0) and ui.key(ui.d,remove,0,0))
                ui.sync(ui.d,0)
                b.expect("d.value===half+half&&!q('send').disabled", "one explicit deletion repairs that exact range")
            self.assertEqual(wire,before_wire)
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])


if __name__ == "__main__":
    unittest.main()
