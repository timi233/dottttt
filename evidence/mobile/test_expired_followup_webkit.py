"""Direct paired page: recheck an expired scope before inviting another draft.

Run: bash evidence/mobile/run_webkit_relay_draft.sh expired-followup
Real loopback TLS/SQLite/WebKitGTK. Only the client clock and network loss are
simulated. No handset or actual model.
"""
from contextlib import ExitStack
import json
from threading import Event, Lock
import unittest
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER


class ExpiredFollowup(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_recheck_before_continuing_after_a_long_read(self):
        other = self.app.new_thread("合成交接")["id"]
        with ExitStack() as stack:
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            emit, drop, lock, seen = host._server._emit, Event(), Lock(), []
            lose_send = Event()
            checked_boots, turns = [], []
            def observe(conn, route, reply, body):
                with lock:
                    if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                        seen.append((route, reply.status))
                        if route == BOOTSTRAP_ROUTE:
                            checked_boots.append(json.loads(body) == {})
                        else:
                            turns.append(json.loads(body)["operation_id"])
                lost = route == SEND_ROUTE and lose_send.is_set()
                if lost:
                    lose_send.clear()
                if reply.status == 200 and (lost or route == BOOTSTRAP_ROUTE and drop.is_set()):
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                    return
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", new=observe))
            def routes():
                with lock:
                    return list(seen)
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "compare")
            comp = host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comp.code), "comparison code")
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.act("document.querySelector('#redeem-action').click()")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "no grant")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length", "ready")
            b.act("""window.q = name => document.querySelector('[data-el='+name+']');
                const oldNow=performance.now.bind(performance); window.offset=0;
                Object.defineProperty(performance, 'now', {value:()=>oldNow()+offset});
                window.ask = text => {const e=q('draft'); e.value=text;
                    e.dispatchEvent(new Event('input',{bubbles:true})); q('send').click();};""")
            reply = "q('reply').textContent==="+json.dumps(_ANSWER)
            def ask(text):
                b.act("ask("+json.dumps(text)+")")
                b.expect(reply+" && q('again').getClientRects().length", "read own synthetic reply")
            ask("第一条合成问题。")
            before = routes()
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled && q('previousReply').textContent==="+json.dumps(_ANSWER), "fresh direct next")
            # Even a locally fresh proof may have been revoked by its owner.
            # Explicit Continue checks the scope once, never sends or rereads.
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE, 200)])
            ask("第二条合成问题。")
            before = routes()
            b.act("offset+=55000")
            drop.set()
            b.activate("[data-el=again]")
            b.expect("q('draft').disabled && "+reply+" && document.querySelector('#connection-title').textContent==='暂时无法核对续聊权限'", "expired grant must not invite a draft while offline")
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE, 200)])
            drop.clear()
            b.act("dispatchEvent(new Event('online'))")
            b.spin(.2)
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE, 200)])
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled && q('draft').value==='' && document.querySelector('#connection-title').textContent==='已核对当前会话' && q('previousReply').textContent==="+json.dumps(_ANSWER), "same-scope explicit continuation")
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE, 200)]*2)
            # Continue has already renewed SEND. The following keyboard
            # submit loses its receipt; an explicit retry must reuse the
            # operation without another bootstrap or model invocation.
            before_retry = routes()
            prior_ids = tuple(turns)
            lose_send.set()
            b.act("const e=q('draft');e.focus();e.value='第三条合成问题。';e.dispatchEvent(new Event('input',{bubbles:true}))")
            b.spin(.08)
            b.enter(ctrl=True)
            b.expect("document.activeElement===q('check') && q('retry').getClientRects().length", "lost send keyboard focus")
            b.activate("[data-el=retry]")
            b.expect(reply+" && document.activeElement===q('replyTitle')", "retried same reply")
            self.assertEqual(routes(), before_retry+[(SEND_ROUTE, 200), (SEND_ROUTE, 200), (REPLY_ROUTE, 200)])
            ids = tuple(turns[len(prior_ids):])
            self.assertEqual(len(ids), 3)
            self.assertTrue(ids[0] and ids == (ids[0],)*3 and ids[0] not in prior_ids)
            self.assertTrue(checked_boots and all(checked_boots))
            before = routes()
            self.assertTrue(host.owner_controls.revoke(phone, self.shared, confirmed=True))
            b.act("offset+=55000")
            b.activate("[data-el=again]")
            b.expect("q('draft').disabled && !q('reply').textContent && !q('previousReply').textContent && document.querySelector('#connection-title').textContent==='续聊权限或回复未能确认'", "revoked follow-up must scrub before editing")
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE, 403)])
            self.assertEqual(len(model()), 3)
            self.assertEqual([r["role"] for r in self.app.history(self.shared)], ["user", "assistant"] * 3)
            self.assertEqual(self.app.history(other), [])

if __name__ == "__main__":
    unittest.main()
