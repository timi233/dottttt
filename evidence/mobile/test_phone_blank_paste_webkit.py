"""A pasted whitespace-only draft must explain why Send is disabled without altering text."""
from contextlib import ExitStack
from ctypes import CDLL, c_uint, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class BlankDraft(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_blank_paste_is_explained_without_stripping_the_draft(self):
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
                window.ime=t=>d.dispatchEvent(new CompositionEvent(t,{bubbles:true}));
                window.desc=()=>d.getAttribute('aria-describedby').split(' ')
                    .map(id=>document.getElementById(id)).filter(n=>n&&!n.hidden).map(n=>n.innerText).join(' ');
                window.raw='　'+String.fromCharCode(10,160,9);window.cue='请写下要发送的内容';""")
            before = list(wire)
            for width in (320,390):
                b.size(width,568)
                font_size(settings,32)
                b.act("write('');d.focus()")
                b.expect("q('send').disabled&&!desc().includes(cue)&&d.getAttribute('aria-invalid')==='false'",
                         "untouched empty draft is not an error")
                b.act("write(raw);d.setSelectionRange(1,3,'backward')")
                b.expect("q('help').innerText.includes(cue)&&desc().includes(cue)",
                                 "a nonempty whitespace-only paste has a visible accessible correction")
                b.expect("q('send').disabled&&d.getAttribute('aria-invalid')==='true'&&d.value===raw&&"
                         "document.activeElement===d&&d.selectionStart===1&&d.selectionEnd===3&&"
                         "d.selectionDirection==='backward'","no whitespace stripped, sent or relocated")
                # Text exported from older documents can be entirely NEL or
                # record separators. The service treats both as blank; a
                # keyboard shortcut must not start a send, even with a selection.
                for blank in ("\u0085", "\u001c\u001d\u001e\u001f", " \u0085\u200d\u001e"):
                    original = json.dumps(blank)
                    b.act("write("+original+");d.focus();d.select()")
                    b.expect("q('send').disabled&&desc().includes(cue)",
                             "blank document separators do not enable Send")
                    b.enter(ctrl=True)
                    b.spin(.15)
                    self.assertEqual(wire, before, "blank text started a network operation")
                    b.expect("q('send').disabled&&d.getAttribute('aria-invalid')==='true'&&"
                             "desc().includes(cue)&&d.value==="+original+"&&"
                             "document.activeElement===d&&d.selectionStart===0&&d.selectionEnd===d.value.length",
                             "blank document separators remain selected and editable")
                b.act("write(raw);ime('compositionstart');d.value=raw+'新'")
                b.expect("!desc().includes(cue)&&d.getAttribute('aria-invalid')==='false'&&q('send').disabled",
                         "do not announce an obsolete error during composition")
                b.act("ime('compositionend')")
                b.expect("!desc().includes(cue)&&d.getAttribute('aria-invalid')==='false'&&!q('send').disabled&&"
                         "d.value===raw+'新'","valid correction enables explicit send and preserves original spacing")
                self.assertEqual(wire,before)
            self.assertEqual(calls(),())
            self.assertEqual(self.app.history(self.shared),[])
            # Clipboard text copied from a rich document can consist entirely
            # of layout marks. It must not create a visually empty chat turn.
            marks = "\u200b\u200d \u200e\u2060\ufe0f"
            b.act("write("+json.dumps(marks)+");d.focus()")
            b.enter(ctrl=True)
            b.spin(.3)
            self.assertEqual(self.app.history(self.shared), [], "invisible-only paste entered the conversation")
            self.assertEqual(list(wire),before, "a blank shortcut cannot start a new operation")
            b.expect("q('send').disabled&&d.value==="+json.dumps(marks)+"&&d.getAttribute('aria-invalid')==='true'&&"
                     "desc().includes(cue)", "keep invisible-only paste editable and explain the blocked send")
            # Preserve joiners, bidi marks, variation selectors and spacing in
            # meaningful messages; the check must not sanitize a user's text.
            full = " \u0085👩\u200d💻，门牌 𠮷。\n\u200fالعربية ✈\ufe0f "
            b.act("write("+json.dumps(full)+")")
            b.expect("!q('send').disabled&&d.value==="+json.dumps(full), "valid mixed text preserved")
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent.length>0", "one explicit synthetic answer")
            self.assertEqual([row["text"] for row in self.app.history(self.shared) if row["role"]=="user"],[full])
            self.assertEqual(len(calls()),1)


if __name__ == "__main__":
    unittest.main()
