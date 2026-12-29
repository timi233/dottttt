"""Ordinary phone Continue rechecks a fresh cached proof before inviting input.

Real private WebKitGTK, same local TLS entry, real pairing/owner consent,
SQLite and synthetic provider only. No actual phone/model or extra transport.
"""
from contextlib import ExitStack
from ctypes import CDLL, c_void_p
import json
from threading import Event, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER


class FreshFollowup(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_fresh_scope_offline_revoke_and_late_recheck_after_disconnect(self):
        other = self.app.new_thread("Another synthetic thread")["id"]
        prompts = ("Synthetic first question", "Synthetic explicit second", "Synthetic message after reconnect")
        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            original = host._server._emit
            seen, lock = [], Lock()
            drop, hold, entered, release = (Event() for _ in range(4))
            stack.callback(release.set)

            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    with lock:
                        seen.append((route, reply.status, json.loads(body)))
                if route == BOOTSTRAP_ROUTE and reply.status == 200:
                    if drop.is_set():
                        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                        return
                    if hold.is_set():
                        hold.clear()
                        entered.set()  # Valid response minted; actual TLS bytes are still withheld.
                        if not release.wait(10):
                            raise AssertionError("held scope receipt not released")
                return original(conn, route, reply, body)

            stack.enter_context(patch.object(host._server, "_emit", observe))

            def wire():
                with lock:
                    return list(seen)

            def delta(before, expected):
                self.assertEqual([(route, status) for route, status, _ in wire()[len(before):]], expected)
                self.assertTrue(all(body == {} for route, _, body in wire() if route == BOOTSTRAP_ROUTE))

            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value=" + json.dumps(invite.secret) +
                  ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "compare")
            comp = host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent===" + json.dumps(comp.code), "comparison")
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.act("document.querySelector('#redeem-action').click()")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'", "no default grant")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            began = monotonic()
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length",
                     "granted actual composer")
            b.act("""window.q=name=>document.querySelector('[data-el='+name+']');
                     window.ask=text=>{const e=q('draft');e.value=text;
                         e.dispatchEvent(new Event('input',{bubbles:true}));q('send').click()};""")
            reply = "q('reply').textContent===" + json.dumps(_ANSWER)
            scrubbed = "q('draft').disabled&&!q('draft').value&&!q('question').textContent" \
                       "&&!q('previousReply').textContent&&!q('reply').textContent"

            def ask(text, completed):
                before = wire()
                b.act("ask(" + json.dumps(text) + ")")
                b.expect(reply + "&&q('again').getClientRects().length", "exact synthetic reply")
                delta(before, [(SEND_ROUTE, 200), (REPLY_ROUTE, 200)])
                self.assertEqual(len(model()), completed)

            ask(prompts[0], 1)

            # A completed card is read-only; returning to the foreground is
            # not a fresh approval or an invitation to type into its old editor.
            before_return = wire()
            gtk = CDLL("libgtk-3.so.0")
            bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
            b.expect("document.hidden", "actual narrow window backgrounded with reply")
            bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
            bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
            b.expect("!document.hidden", "actual narrow window brought back")
            self.assertEqual(wire(),before_return)
            b.expect("q('draft').disabled&&q('send').disabled&&"+reply+
                     "&&q('again').getClientRects().length"
                     "&&document.querySelector('#connection-title').textContent==='本条回复已显示'"
                     "&&document.querySelector('#connection-detail').textContent.includes('继续提问')"
                     "&&document.querySelector('#connection-detail').textContent.includes('重新核对')",
                     "completed read-only card must not advertise a writable composer after return")
            self.assertLess(monotonic() - began, 15, "test must use a fresh cached proof")

            # A cached proof is still fresh, but the explicit next-question
            # check encounters a real failed receipt. Keep the original reply
            # read-only and invite no unsendable new draft.
            before = wire()
            drop.set()
            b.activate("[data-el=again]")
            b.expect("q('draft').disabled&&" + reply +
                     "&&document.querySelector('#connection-title').textContent==='暂时无法核对续聊权限'",
                     "offline scope check opened a new editor or discarded the old reply")
            delta(before, [(BOOTSTRAP_ROUTE, 200)])
            self.assertEqual(len(model()), 1)
            drop.clear()
            b.act("dispatchEvent(new Event('online'))")
            b.spin(.2)
            delta(before, [(BOOTSTRAP_ROUTE, 200)])  # No automatic retry on reconnect.
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&!q('draft').value&&q('previousReply').textContent===" + json.dumps(_ANSWER),
                     "explicit same-scope recheck did not open the empty editor")
            delta(before, [(BOOTSTRAP_ROUTE, 200)] * 2)
            ask(prompts[1], 2)

            # An already minted positive response cannot reattach a retired
            # view. Disconnect explicitly while the check is held, revoke and
            # grant again, connect afresh before releasing the late response.
            before = wire()
            hold.set()
            try:
                b.activate("[data-el=again]")
                deadline = monotonic() + 6
                while not entered.is_set() and monotonic() < deadline:
                    b.spin(.025)
                self.assertTrue(entered.is_set())
                b.expect("q('draft').disabled&&" + reply +
                         "&&document.querySelector('#connection-title').textContent==='正在核对能否继续'",
                         "pending check opened a draft before the original receipt")
                self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
                b.activate("#connection-action")
                b.expect(scrubbed + "&&document.querySelector('#connection-title').textContent==='本页已断开'",
                         "disconnect failed to scrub the retired view")
                self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
                b.activate("#connection-action")
                b.expect("!q('draft').disabled&&!q('draft').value&&!q('question').textContent"
                         "&&!q('previousReply').textContent&&!q('reply').textContent",
                         "fresh connection carried old content")
                release.set()
                b.spin(.3)
                b.expect("!q('draft').disabled&&!q('draft').value&&!q('previousReply').textContent"
                         "&&document.querySelector('#connection-title').textContent==='已核对当前会话'",
                         "late receipt changed the new connection")
                delta(before, [(BOOTSTRAP_ROUTE, 200)] * 2)
            finally:
                release.set()
            ask(prompts[2], 3)

            # Most important regression: revoke immediately after the last
            # reply, not after a fabricated browser-cache expiry. Old product
            # invited a second draft, then sent it to a denied route.
            before = wire()
            self.assertLess(monotonic() - began, 30, "fresh scope check must not rely on token expiry")
            self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
            b.activate("[data-el=again]")
            b.expect(scrubbed + "&&document.querySelector('#connection-title').textContent==='续聊权限或回复未能确认'",
                     "fresh withdrawn proof admitted a writable draft")
            delta(before, [(BOOTSTRAP_ROUTE, 403)])
            self.assertEqual(len(model()), 3)
            expected = [(role, text) for prompt in prompts for role, text in (("user", prompt), ("assistant", _ANSWER))]
            self.assertEqual([(row["role"], row["text"]) for row in self.app.history(self.shared)], expected)
            self.assertEqual(self.app.history(other), [])
            print("ACTUAL_WEBKIT fresh continuation: offline preserves reply/no auto retry; held old scope cannot"
                  " overwrite reconnected editor; revoked fresh proof denies before editing; 3 explicit sends, 3 replies",
                  flush=True)


if __name__ == "__main__":
    unittest.main()
