"""Touch-sized navigation across a long ordinary first-party reply in isolated WebKitGTK."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_uint, c_void_p
import json
import unittest
from threading import Event
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class LongReplyNavigation(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_skip_to_continuation_without_starting_or_resending(self):
        # Many visible lines at 200% text; no real user or model content.
        answer = "\n".join(f"第 {n} 段｜合成路线：步行到下一个站点。" for n in range(1, 53))
        prompt = "\n".join(f"合成路线 {n}：先核对这个站点。" for n in range(1, 14))
        ready = Event()
        def stub_response(_):
            return 200 if ready.wait(8) else 503
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(stub_response, answer=lambda _: answer))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            orig, wire = host._server._emit, []
            def observe(conn, route, reply, body):
                wire.append((route, reply.status))
                return orig(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            stack.callback(ready.set)
            b = fixture.TouchWindow(stack, self.cert)
            pointer = Input(stack,b)
            bind(CDLL("libgtk-3.so.0"),"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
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
            try:
                b.expect("document.querySelector('.mc-shell').dataset.phase==='sending'&&"
                         "q('draft').disabled&&!q('questionToggle').hidden&&"
                         "q('questionToggle').getAttribute('aria-expanded')==='false'",
                         "long pending message is folded by default and cannot be submitted twice")
                b.activate("[data-el=questionToggle]")
                b.expect("q('questionToggle').getAttribute('aria-expanded')==='true'&&"
                         "q('question').textContent===" + json.dumps(prompt),
                         "explicit expand reveals the entire pending question")
                b.activate("[data-el=questionToggle]")
            finally:
                ready.set()
            b.expect("q('reply').textContent===" + json.dumps(answer) + "&&!q('again').hidden", "full explicit reply")
            before = list(wire)
            for width, height in ((320,568), (390,844), (844,390)):
                with self.subTest(width=width):
                    b.size(width,height)
                    # Read from the first line as a touch user would. The existing next-turn
                    # button below the long reply remains useful after reading it to the end.
                    b.act("q('replyTitle').scrollIntoView({block:'start'})")
                    b.expect("q('replyTitle').getBoundingClientRect().top>=-1&&"
                             "q('again').getBoundingClientRect().top>4*innerHeight",
                             "full-sized reply genuinely places its continuation several screens away")
                    b.expect("q('replyJump')&&!q('replyJump').hidden&&"
                             "q('replyJump').getBoundingClientRect().top>=0&&"
                             "q('replyJump').getBoundingClientRect().bottom<innerHeight&&"
                             "q('replyJump').getBoundingClientRect().height>=44",
                             "no visible touch target to reach the follow-up action from a long reply")
                    if width == 320:
                        pointer.phone("[data-el=replyJump]")
                    else:
                        b.activate("[data-el=replyJump]")
                    b.expect("document.activeElement===q('again')&&q('again').getBoundingClientRect().top>=0&&"
                             "q('again').getBoundingClientRect().bottom<=innerHeight&&"
                             "q('reply').textContent===" + json.dumps(answer) + "&&q('draft').disabled",
                             "jump reaches the original action and does not begin a new turn")
                    self.assertEqual(wire,before)
            # The shortcut remains compact-viewport-only, even for this long reply.
            b.size(1100,780)
            b.expect("innerHeight>=720&&q('replyJump').hidden&&!q('again').hidden", "wide, tall layout preserves its existing continuation")
            self.assertEqual(wire,before)
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&!q('draft').value&&q('replyJump').hidden",
                     "only the original explicit action opens the next editor")
            self.assertEqual([r for r,s in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE])
            self.assertEqual([(r['role'],r['text']) for r in self.app.history(self.shared)],[('user',prompt),('assistant',answer)])
            self.assertEqual(len(calls()),1)

if __name__ == '__main__':
    unittest.main()
