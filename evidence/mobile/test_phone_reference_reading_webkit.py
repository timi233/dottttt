"""Check reading the previous reply while composing a follow-up on a small phone.

Real, isolated WebKitGTK; synthetic loopback response and explicit first turn.
No model inference, actual handset, downloads or external services.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
import json
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class ReferenceReader(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_long_reference_reaches_tail_without_losing_the_draft(self):
        answer = "\n".join(f"{n}｜周末路线的第 {n} 个停靠点。步行三分钟。"
                           for n in range(1, 49))
        prompt, draft = "给我列出合成路线", "把最后两个停靠点换个顺序。"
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
            b.act("type(" + json.dumps(draft) + ");q('draft').setSelectionRange(2,5)")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,24)
            b.expect("getComputedStyle(q('draft')).fontSize==='24px'&&innerWidth===320", "real large text on 320px screen")
            before = list(wire)
            b.activate("[data-el=previous] summary")
            b.expect("q('previous').open", "open the previous answer without a network request")
            b.tab()
            try:
                b.expect("document.activeElement===q('previousReply')", "Tab must reach the reference")
            except AssertionError:
                b.expect("q('previousReply').getBoundingClientRect().height>innerHeight*4", "long reference actually expands the document")
                self.fail("Tab skipped the reference; expanded text pushes the draft more than four screens away")
            b.expect("q('previousReply').scrollHeight>q('previousReply').clientHeight&&"
                     "q('previousReply').clientHeight>0&&q('previousReply').clientHeight<=innerHeight/2&&"
                     "document.documentElement.scrollWidth<=innerWidth&&"
                     "q('previousReply').getAttribute('role')==='region'&&"
                     "document.getElementById(q('previousReply').getAttribute('aria-labelledby'))===q('previous').querySelector('summary')",
                     "bounded, named, independently readable previous reply")
            b.act("window.beforeY=scrollY")
            x11, xt = CDLL("libX11.so.6"), CDLL("libXtst.so.6")
            d = bind(x11,"XOpenDisplay",c_void_p,c_char_p)(None)
            self.assertTrue(d)
            stack.callback(bind(x11,"XCloseDisplay",c_int,c_void_p),d)
            # End of the inner region, not the end of the document.
            code = bind(x11,"XKeysymToKeycode",c_int,c_void_p,c_ulong)(d,0xff57)
            press = bind(xt,"XTestFakeKeyEvent",c_int,c_void_p,c_int,c_int,c_ulong)
            self.assertTrue(press(d,code,1,0) and press(d,code,0,0))
            bind(x11,"XSync",c_int,c_void_p,c_int)(d,0)
            b.expect("(()=>{const e=q('previousReply');return e.scrollTop>0&&"
                     "e.scrollTop+e.clientHeight>=e.scrollHeight-2&&Math.abs(scrollY-beforeY)<2})()",
                     "real End reads the last line without scrolling the draft away")
            b.expect("q('draft').value===" + json.dumps(draft) + "&&q('draft').selectionStart===2&&q('draft').selectionEnd===5",
                     "existing draft and selection unchanged")
            self.assertEqual(wire,before)
            # Reader -> editor is a separate action from the initial reply's
            # "continue" (which starts a new turn). It must not traverse Send
            # or a help panel, or reset the in-progress edit/selection.
            user_input = Input(stack,b)
            gtk = CDLL("libgtk-3.so.0")
            bind(gtk,"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            for width in (320,390):
                b.size(width,568); b.spin(.15)
                b.expect("innerWidth===" + str(width) + "&&getComputedStyle(q('draft')).fontSize==='32px'",
                         "200 percent actual type")
                if not user_input.read("q('previous').open", "disclosure state"):
                    b.activate("[data-el=previous] summary")
                # Reach the scroll region in normal document order; read its
                # last line with a real End, then advance with a physical Tab.
                b.act("q('previousTitle').focus()"); b.tab()
                b.expect("document.activeElement===q('previousReply')","readable region focus")
                self.assertTrue(press(d,code,1,0) and press(d,code,0,0))
                bind(x11,"XSync",c_int,c_void_p,c_int)(d,0)
                b.expect("q('previousReply').scrollTop+q('previousReply').clientHeight>=q('previousReply').scrollHeight-2",
                         "read last reference line")
                # Select only the focused reference, not the draft, phone
                # controls, or explanatory copy. The browser owns Copy.
                ctrl = user_input.keysym(user_input.d, 0xffe3)
                key_a = user_input.keysym(user_input.d, ord('a'))
                for key, down in ((ctrl, 1), (key_a, 1), (key_a, 0), (ctrl, 0)):
                    self.assertTrue(user_input.key(user_input.d, key, down, 0))
                user_input.sync(user_input.d, 0)
                b.expect("document.activeElement===q('previousReply')&&getSelection().rangeCount===1&&"
                         "q('previousReply').contains(getSelection().getRangeAt(0).commonAncestorContainer)&&"
                         "getSelection().getRangeAt(0).cloneContents().textContent===" + json.dumps(answer),
                         "Select All must not include unrelated page text outside the reference")
                self.assertEqual(wire,before)
                b.tab()
                active = user_input.read("(()=>{const e=document.activeElement;return [e.tagName,e.id,e.dataset.el||'',e.textContent.trim().slice(0,20)]})()","focus after reading")
                self.assertEqual(active[2],"returnToDraft",f"{width}px: next Tab from the reply went to {active!r}")
                b.expect("q('returnToDraft').type==='button'&&q('returnToDraft').textContent.includes('草稿')&&"
                         "document.documentElement.scrollWidth<=innerWidth","visible, named, nonsubmitting action")
                if width==320: user_input.phone("[data-el=returnToDraft]")
                else: b.enter()
                b.expect("!q('previous').open&&document.activeElement===q('draft')&&"
                         "q('draft').getBoundingClientRect().bottom>0&&q('draft').getBoundingClientRect().top<innerHeight",
                         "return to the visible editor")
                b.expect("q('draft').value===" + json.dumps(draft) + "&&q('draft').selectionStart===2&&q('draft').selectionEnd===5&&"
                         "q('previousReply').textContent===" + json.dumps(answer),"draft selection and reference preserved")
                self.assertEqual(wire,before)
            b.activate("[data-el=previous] summary")
            b.expect("q('previous').open","reopened before background scrubs local reference")
            bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
            b.expect("document.hidden&&!q('previousReply').textContent&&q('previous').hidden","reference cleared on actual background")
            bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
            bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
            b.expect("!document.hidden&&q('draft').value===" + json.dumps(draft) + "&&!q('previousReply').textContent",
                     "foreground keeps only the unsent draft")
            self.assertEqual(wire,before)
            self.assertEqual([r for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE])
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],[('user',prompt),('assistant',answer)])
            self.assertEqual(len(calls()),1)

if __name__ == '__main__':
    unittest.main()
