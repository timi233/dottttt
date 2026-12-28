"""Actual private WebKitGTK return/reopen before first and subsequent direct sends.

Run in the isolated network/mount/display fixture only. The native GTK
window is hidden and shown, producing real document visibility events. All
pairing, authorizations, wire and history are genuine. No handset or model.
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
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider, _ANSWER

class ReturnControl(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp
    def test_first_send_receipt_stays_next_to_question_during_actual_read(self):
        # Existing opted-in direct HTTPS composer. The fixture provider returns
        # a fixed local string without inference. Hold only actual wire receipt
        # delivery after the desktop has processed the request.
        first="首条已确认送达的合成原文"
        second="第二条送达回执丢失的合成原文"
        other=self.app.new_thread("另一个隔离会话")["id"]
        with ExitStack() as stack:
            port, stub=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,
                workbench=self.work,thread_id=self.shared,cert_file=self.cert,key_file=self.key,
                verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            original=host._server._emit
            hold,entered,release,drop=(Event() for _ in range(4))
            stack.callback(release.set)
            wire,lock=[],Lock()
            def observe(conn,route,reply,body):
                if route in (BOOTSTRAP_ROUTE,SEND_ROUTE,REPLY_ROUTE):
                    with lock:wire.append((route,reply.status,json.loads(body)))
                if route==SEND_ROUTE and reply.status==200 and drop.is_set():
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                    return
                if route==REPLY_ROUTE and reply.status==200 and hold.is_set():
                    hold.clear();entered.set()
                    if not release.wait(8): return
                return original(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            b=fixture.TouchWindow(stack,self.cert);b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pair entry")
            invitation=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invitation.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","TLS comparison")
            comp=host.pairing.snapshot().comparison;self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","pair alone cannot send")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled","same conversation editor")
            b.act("window.q=name=>document.querySelector('[data-el='+name+']')")
            def type_send(text):
                b.act("q('draft').value="+json.dumps(text)+";q('draft').dispatchEvent(new Event('input',{bubbles:true}))")
                b.activate("[data-el=send]")
            def wait_read():
                end=monotonic()+5
                while not entered.is_set() and monotonic()<end: b.spin(.025)
                self.assertTrue(entered.is_set(),"actual reply is held")
            def current_history():
                return [(row["role"],row["text"]) for row in self.app.history(self.shared)]
            hold.set()
            try:
                type_send(first);wait_read()
                self.assertEqual(current_history(),[("user",first),("assistant",_ANSWER)])
                with lock:self.assertEqual([r for r,_,_ in wire if r in (SEND_ROUTE,REPLY_ROUTE)],[SEND_ROUTE,REPLY_ROUTE])
                b.expect("q('question').textContent==="+json.dumps(first)+"&&!q('reply').textContent&&"
                         "document.querySelector('#connection-title').textContent==='电脑已收到消息'&&"
                         "q('questionTitle').textContent==='电脑已收到消息'",
                         "confirmed first-send delivery must stay next to the question while read is pending")
                b.act("q('questionTitle').scrollIntoView({block:'start'})")
                b.expect("""(()=>{
                    const receipt=q('questionTitle').getBoundingClientRect(),
                          banner=document.querySelector('#connection-title').getBoundingClientRect();
                    return receipt.top>=0&&receipt.bottom<=innerHeight&&banner.bottom<=0;
                })()""","actual small screen reads inline receipt with connection banner offscreen")
            finally:release.set()
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&q('again').getClientRects().length","first exact reply")
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled","explicit fresh continuation")
            drop.set()
            type_send(second)
            b.expect("q('questionTitle').textContent==='送达情况未确认'&&q('check').getClientRects().length",
                     "lost SEND does not prove delivery")
            drop.clear();entered.clear();release.clear();hold.set()
            try:
                b.activate("[data-el=check]");wait_read()
                b.expect("q('question').textContent==="+json.dumps(second)+"&&!q('reply').textContent&&"
                         "q('questionTitle').textContent==='送达情况未确认'",
                         "manual check cannot invent a missing positive SEND receipt")
            finally:release.set()
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&q('again').getClientRects().length","second recovered reply")
            self.assertEqual(current_history(),[("user",first),("assistant",_ANSWER),("user",second),("assistant",_ANSWER)])
            self.assertEqual(self.app.history(other),[])
            with lock:
                actual=[(r,body) for r,_,body in wire if r in (SEND_ROUTE,REPLY_ROUTE)]
            self.assertEqual([r for r,_ in actual],[SEND_ROUTE,REPLY_ROUTE,SEND_ROUTE,REPLY_ROUTE])
            self.assertEqual([body["prompt"] for _,body in actual],[first,first,second,second])
            self.assertTrue(all(body["thread_id"]==self.shared for _,body in actual))
            self.assertEqual(actual[0][1]["operation_id"],actual[1][1]["operation_id"])
            self.assertEqual(actual[2][1]["operation_id"],actual[3][1]["operation_id"])
            self.assertNotEqual(actual[0][1]["operation_id"],actual[2][1]["operation_id"])
            self.assertEqual(len(stub()),2)

    def interrupted_direct_read(self, *, revoked=False, hold_send=False, return_before_ack=False):
        """A real direct read must not paint across a visibility interruption.
        The fixed local HTTP responder is not a model or a physical phone.
        """
        first="首条已确认送达、但回复跨后台的合成原文"
        second="返回后明确新发的另一条合成原文"
        other=self.app.new_thread("另一个隔离会话")["id"]
        with ExitStack() as stack:
            port,stub=stack.enter_context(_synthetic_provider(lambda _:200))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,
                workbench=self.work,thread_id=self.shared,cert_file=self.cert,key_file=self.key,
                verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            original=host._server._emit
            entered,release=Event(),Event()
            stack.callback(release.set)
            wire,lock=[],Lock()
            parked=SEND_ROUTE if hold_send else REPLY_ROUTE
            def observe(conn,route,reply,body):
                if route in (BOOTSTRAP_ROUTE,SEND_ROUTE,REPLY_ROUTE):
                    with lock:wire.append((route,reply.status,json.loads(body)))
                if route==parked and reply.status==200 and not entered.is_set():
                    entered.set()
                    if not release.wait(8):return
                return original(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            def all_calls():
                with lock:return list(wire)
            def moves():
                return [(r,status,body) for r,status,body in all_calls() if r in (SEND_ROUTE,REPLY_ROUTE)]
            def rows():
                return [(row["role"],row["text"]) for row in self.app.history(self.shared)]

            b=fixture.TouchWindow(stack,self.cert);b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","actual pair")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","TLS comparison")
            comp=host.pairing.snapshot().comparison;self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","pair alone no send")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled","same thread editor")
            b.act("window.q=name=>document.querySelector('[data-el='+name+']');"
                  "window.replyPainted=false;"
                  "new MutationObserver(()=>{if(q('reply').textContent)replyPainted=true;}).observe(q('reply'),"
                  "{childList:true,characterData:true,subtree:true})")
            def type_send(text):
                b.act("q('draft').value="+json.dumps(text)+";q('draft').dispatchEvent(new Event('input',{bubbles:true}))")
                b.activate("[data-el=send]")
            type_send(first)
            try:
                end=monotonic()+5
                while not entered.is_set() and monotonic()<end:b.spin(.025)
                self.assertTrue(entered.is_set(),"genuine original TLS result held")
                expected=[SEND_ROUTE] if hold_send else [SEND_ROUTE,REPLY_ROUTE]
                self.assertEqual([r for r,_,_ in moves()],expected)
                op=moves()[0][2]["operation_id"]
                history=[("user",first),("assistant",_ANSWER)]
                self.assertEqual(rows(),history);self.assertEqual(len(stub()),1)
                if not hold_send:
                    b.expect("q('questionTitle').textContent==='电脑已收到消息'&&!q('reply').textContent",
                             "delivery already verified before actual reply interrupted")
                gtk=CDLL("libgtk-3.so.0")
                bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
                b.expect("document.hidden","actual phone-sized WebKit background")
                if revoked:self.assertTrue(host.owner_controls.revoke(phone,self.shared,confirmed=True))
                if hold_send and not return_before_ack:
                    # SEND ack becomes known while the window remains hidden.
                    # No automatic original-body READ can start in background.
                    release.set()
                    b.expect("document.hidden&&q('questionTitle').textContent==='电脑已收到消息'&&"
                             "q('check').getClientRects().length&&!q('reply').textContent",
                             "actual background SEND completion remains read-only, waiting for visible tap")
                    self.assertEqual([r for r,_,_ in moves()],[SEND_ROUTE])
                bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
                bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
                b.expect("!document.hidden","actual foreground")
                if not hold_send or return_before_ack:release.set()
                try:
                    b.expect("q('questionTitle').textContent==='电脑已收到消息'&&q('draft').disabled&&"
                             "q('check').getClientRects().length&&!q('reply').textContent&&!replyPainted&&"
                             "document.querySelector('#connection-title').textContent==='暂未取回回复'",
                             "late genuine read across interruption must not paint and must keep exact read-only recovery")
                except AssertionError:
                    # Diagnose an actual disclosure, not only an aggregate
                    # status/selector mismatch. Never print the private body.
                    if not hold_send:
                        b.expect("replyPainted&&q('reply').textContent==="+json.dumps(_ANSWER),
                                 "late receipt did not leave a verified read-only state")
                        self.fail("genuine old reply text rendered after interruption")
                    raise
                self.assertEqual([r for r,_,_ in moves()],expected)
                self.assertEqual([r for r,_,_ in all_calls() if r==BOOTSTRAP_ROUTE],[BOOTSTRAP_ROUTE]*2)
                b.spin(.2);self.assertEqual([r for r,_,_ in moves()],expected)
                self.assertEqual(rows(),history);self.assertEqual(len(stub()),1)
            finally:
                release.set()
            before=all_calls()
            b.activate("[data-el=check]")
            if revoked:
                b.expect("q('draft').disabled&&!q('question').textContent&&!q('reply').textContent&&!replyPainted",
                         "old scope explicitly revoked; fresh read refuses without disclosure")
                self.assertEqual([(r,status,body) for r,status,body in all_calls()[len(before):]],
                                 [(BOOTSTRAP_ROUTE,403,{})])
                self.assertEqual([(r,status) for r,status,_ in moves()],
                                 [(SEND_ROUTE,200),(REPLY_ROUTE,200)])
                self.assertEqual(rows(),history);self.assertEqual(len(stub()),1)
                return
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&q('again').getClientRects().length",
                     "explicit fresh read returns only original exact reply")
            actual=moves()
            self.assertEqual([(r,status) for r,status,_ in all_calls()[len(before):]],
                             [(BOOTSTRAP_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual(all_calls()[len(before)][2],{})
            self.assertEqual([r for r,_,_ in actual],expected+[REPLY_ROUTE])
            self.assertTrue(all(body["operation_id"]==op and body["prompt"]==first
                                and body["thread_id"]==self.shared for _,_,body in actual))
            self.assertEqual(len(stub()),1);self.assertEqual(rows(),history)
            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&!q('draft').value&&q('previousReply').textContent==="+json.dumps(_ANSWER),
                     "explicit continuation opens empty composer, no replay")
            self.assertEqual(moves(),actual)
            type_send(second)
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER),"second independent result")
            final=moves()
            self.assertEqual([(r,status) for r,status,_ in final[len(actual):]],[(SEND_ROUTE,200),(REPLY_ROUTE,200)])
            new=final[len(actual)][2]
            self.assertNotEqual(new["operation_id"],op);self.assertEqual(new["prompt"],second)
            self.assertEqual(new["thread_id"],self.shared);self.assertEqual(final[-1][2],new)
            self.assertEqual(rows(),history+[("user",second),("assistant",_ANSWER)])
            self.assertEqual(len(stub()),2);self.assertEqual(self.app.history(other),[])

    def test_direct_late_read_after_background_remains_exact_manual_recovery(self):
        self.interrupted_direct_read()

    def test_direct_late_read_after_background_and_revoke_never_paints(self):
        self.interrupted_direct_read(revoked=True)

    def test_direct_send_ack_received_in_background_defers_original_read(self):
        self.interrupted_direct_read(hold_send=True)

    def test_direct_send_ack_after_background_return_defers_original_read(self):
        self.interrupted_direct_read(hold_send=True,return_before_ack=True)

    def offline_read_contract(self, *, running):
        # A genuine TLS SEND is admitted once. This fixture cuts a real
        # request's browser receipt or reply, while the fixed loopback
        # responder and exact SQLite conversation remain authoritative.
        from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
        prompt="同一条合成手机消息：中断读取后不得重复执行。"
        other=self.app.new_thread("隔离对话")["id"]
        entered,release=Event(),Event()
        def answer(_):
            entered.set()
            return (200 if release.wait(8) else 503) if running else 200
        with ExitStack() as stack:
            stack.callback(release.set)
            port,provider=stack.enter_context(_synthetic_provider(answer))
            host=stack.enter_context(open_first_party_mobile_host(enabled=True,assistant=self.app,
                workbench=self.work,thread_id=self.shared,cert_file=self.cert,key_file=self.key,
                verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            actual=host._server._emit
            drop_scope=Event();wire,lock=[],Lock()
            lost_send=not running
            def emit(conn,route,reply,body):
                nonlocal lost_send
                if route in (BOOTSTRAP_ROUTE,SEND_ROUTE,REPLY_ROUTE):
                    with lock:wire.append((route,reply.status,json.loads(body),json.loads(reply.body)))
                cut=route==BOOTSTRAP_ROUTE and drop_scope.is_set()
                if route==SEND_ROUTE and reply.status==200 and lost_send:
                    lost_send=False;cut=True
                if cut:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                    return
                return actual(conn,route,reply,body)
            stack.enter_context(patch.object(host._server,"_emit",emit))
            def calls():
                with lock:return list(wire)
            def rows():
                return [(row["role"],row["text"]) for row in self.app.history(self.shared)]
            def wait_for(predicate):
                end=monotonic()+5
                while not predicate() and monotonic()<end:b.spin(.025)
                self.assertTrue(predicate())
            b=KeyboardPhone(stack,self.cert);b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pair entry")
            invite=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invite.secret)+";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","real TLS comparison")
            shown=host.pairing.snapshot().comparison;self.assertTrue(host.pairing.approve(shown,shown.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","pair alone no grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled","approved composer")
            b.act("""window.q=name=>document.querySelector('[data-el='+name+']');
              window.realFetch=window.fetch.bind(window);window.cutOnStart=false;window.failBeforeWire=false;
              window.fetch=(url,opts)=>{
                if(String(url).endsWith('/api/mobile/chat/send')&&(cutOnStart||failBeforeWire)){
                  const cut=new AbortController();
                  if(cutOnStart){cutOnStart=false;window.cutOriginal=()=>cut.abort();}
                  else {failBeforeWire=false;cut.abort();}
                  return realFetch(url,{...opts,signal:cut.signal});
                }
                return realFetch(url,opts);
              };""")
            b.act("q('draft').value="+json.dumps(prompt)+
                  ";q('draft').dispatchEvent(new Event('input',{bubbles:true}));q('draft').focus();")
            if running:b.act("cutOnStart=true")
            b.enter(ctrl=True)
            try:
                wait_for(entered.is_set)
                if running:
                    b.expect("typeof cutOriginal==='function'","genuine accepted SEND awaiting browser receipt")
                    b.act("cutOriginal()")
                b.expect("document.activeElement===q('check')&&q('check').getClientRects().length&&"
                         "q('question').textContent==="+json.dumps(prompt)+"&&!q('reply').textContent",
                         "interrupted original send leaves same keyboard recovery control")
                self.assertEqual(len(provider()),1)
                if running:
                    self.assertEqual(rows(),[("user",prompt)])
                    b.enter()
                    b.expect("q('state').textContent==='等待回复'&&document.activeElement===q('check')&&"
                             "q('questionTitle').textContent==='电脑已收到消息'&&q('retry').hidden",
                             "actual exact READ running receipt is affirmative and read-only")
                    received=calls()[-1]
                    self.assertEqual((received[0],received[1],received[3]),(REPLY_ROUTE,200,{"state":"running"}))
                    original=received[2]
                    before=calls()
                    b.act("dispatchEvent(new Event('offline'))")
                    drop_scope.set()
                    try:
                        b.enter()
                        b.expect("q('state').textContent==='已送达，回复暂未取回'&&document.activeElement===q('check')&&"
                                 "q('questionTitle').textContent==='电脑已收到消息'&&q('retry').hidden",
                                 "offline empty bootstrap failure preserves known running receipt and focus")
                        self.assertEqual([(r,p) for r,_,p,_ in calls()[len(before):]],[(BOOTSTRAP_ROUTE,{})])
                    finally:drop_scope.clear()
                    self.assertEqual(rows(),[("user",prompt)])
                    release.set()
                    wait_for(lambda:any(r==SEND_ROUTE for r,_,_,_ in calls()))
                    before=calls()
                    b.act("dispatchEvent(new Event('online'))")
                    b.spin(.15);self.assertEqual(calls(),before)
                    b.enter()
                    b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&document.activeElement===q('replyTitle')",
                             "explicit current empty BOOT and same old READ recovers finished reply")
                    self.assertEqual([(r,p) for r,_,p,_ in calls()[len(before):]],
                                     [(BOOTSTRAP_ROUTE,{}),(REPLY_ROUTE,original)])
                    moves=[(r,p) for r,_,p,_ in calls() if r in (SEND_ROUTE,REPLY_ROUTE)]
                    self.assertEqual([r for r,_ in moves],[REPLY_ROUTE,SEND_ROUTE,REPLY_ROUTE])
                    self.assertTrue(all(p==original for _,p in moves))
                else:
                    self.assertEqual(rows(),[("user",prompt),("assistant",_ANSWER)])
                    original=[p for r,_,p,_ in calls() if r==SEND_ROUTE][0]
                    b.tab();b.expect("document.activeElement===q('retry')","original exact-ID retry keyboard focus")
                    before=calls()
                    # Browser offline hint plus an aborted fetch before wire:
                    # no test fakes a success or dispatches another operation.
                    b.act("dispatchEvent(new Event('offline'));failBeforeWire=true")
                    b.enter()
                    b.expect("document.activeElement===q('check')&&q('check').getClientRects().length",
                             "offline same-ID retry returns to non-resend focus")
                    self.assertEqual(calls(),before)
                    b.act("dispatchEvent(new Event('online'))")
                    b.spin(.15);self.assertEqual(calls(),before)
                    b.tab();b.expect("document.activeElement===q('retry')","explicit retry selection")
                    b.enter()
                    b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&document.activeElement===q('replyTitle')",
                             "same-ID retry result, fresh READ scope, reply keyboard focus")
                    self.assertEqual([(r,p) for r,_,p,_ in calls()[len(before):]],
                                     [(SEND_ROUTE,original),(BOOTSTRAP_ROUTE,{}),(REPLY_ROUTE,original)])
                    b.tab();b.expect("document.activeElement===q('again')","continue keyboard focus")
                    before=calls();b.enter()
                    b.expect("document.activeElement===q('draft')&&!q('draft').disabled&&!q('draft').value",
                             "explicit next scope yields new blank focused editor")
                    self.assertEqual([(r,p) for r,_,p,_ in calls()[len(before):]],[(BOOTSTRAP_ROUTE,{})])
                self.assertEqual(len(provider()),1)
                self.assertEqual(rows(),[("user",prompt),("assistant",_ANSWER)])
                self.assertEqual(self.app.history(other),[])
            finally:
                release.set()

    def test_actual_running_receipt_offline_check_renews_before_original_read(self):
        self.offline_read_contract(running=True)

    def test_actual_exact_send_retry_after_offline_renews_read_before_focus(self):
        self.offline_read_contract(running=False)

    def test_network_return_rechecks_unsent_draft_after_desktop_change(self):
        # Real WebKit + HTTPS + SQLite. Only the connectivity notification is
        # synthesized: no physical phone, external link or host networking.
        # The interrupted bootstrap and delayed receipt are real server replies.
        with ExitStack() as stack:
            other = self.app.new_thread("合成同名会话")["id"]
            self.app.append(other, "user", "另一个会话的私有合成文字")
            port, model = stack.enter_context(_synthetic_provider(lambda _:200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _:True,
                local_model=LoopbackMobileTextProvider("synthetic",port,enabled=True,timeout_seconds=12)))
            emit, wire, lock = host._server._emit, [], Lock()
            drop, hold, entered, release = (Event() for _ in range(4))
            stack.callback(release.set)
            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    with lock:
                        wire.append((route, reply.status, json.loads(body)))
                if route == BOOTSTRAP_ROUTE and reply.status == 200:
                    if drop.is_set():
                        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                        return
                    if hold.is_set():
                        hold.clear()
                        entered.set()
                        if not release.wait(8):
                            raise AssertionError("held bootstrap receipt not released")
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server,"_emit",observe))
            def records():
                with lock: return tuple(wire)
            def routes():
                return [(route,status) for route,status,_ in records()]

            b = fixture.TouchWindow(stack,self.cert); b.size(320,568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length","pair")
            invitation=host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value="+json.dumps(invitation.secret)+
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden","comparison")
            comp=host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp,comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'","no default grant")
            phone,=host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone,confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled","paired editor")
            b.act("window.q=name=>document.querySelector('[data-el='+name+']');"
                  "Object.defineProperty(navigator,'onLine',{configurable:true,value:true});")
            original="连接回来后才发送的草稿 🌿"
            edited="修改后的唯一发送内容"
            def write(value):
                b.act("q('draft').value="+json.dumps(value)+";q('draft').dispatchEvent(new Event('input',{bubbles:true}));")
                b.expect("q('draft').value==="+json.dumps(value)+"&&!q('send').disabled","exact unsent draft")
            def interrupted():
                b.act("Object.defineProperty(navigator,'onLine',{configurable:true,value:false});"
                      "window.dispatchEvent(new Event('offline'));"
                      "Object.defineProperty(navigator,'onLine',{configurable:true,value:true});"
                      "window.dispatchEvent(new Event('online'));")
            write(original)
            b.act("window.originalEditor=q('draft')")
            before=routes()
            interrupted()
            # Desktop appends while the phone is disconnected. The synthetic
            # title mutation exercises the stable thread ID, not a new UI.
            self.app.append(self.shared,"user","电脑端追加的合成记录")
            with self.app._tx(True):
                self.app._db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                                     ("合成同名会话",self.shared))
            b.expect("navigator.onLine&&q('draft')===originalEditor&&q('draft').value==="+json.dumps(original),
                     "network return must retain its exact editor and text")
            self.assertEqual(routes(),before, "neither offline nor online may auto-dispatch")

            drop.set()
            try:
                b.activate("[data-el=send]")
                deadline=monotonic()+5
                while len(routes())==len(before) and monotonic()<deadline: b.spin(.025)
                self.assertEqual(routes()[len(before)],(BOOTSTRAP_ROUTE,200),
                                 "first post after network return must be empty bootstrap")
                b.expect("q('draft').value==="+json.dumps(original)+"&&!q('send').disabled&&"
                         "document.querySelector('#connection-title').textContent==='消息没有发出'",
                         "a stale proof dispatched plaintext after network return instead of empty revalidation")
            finally: drop.clear()
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            self.assertEqual(model(),())
            self.assertEqual([r["text"] for r in self.app.history(self.shared)],["电脑端追加的合成记录"])

            write(edited)
            # A positive empty scope receipt already in flight when the
            # network changes again must not release the edited draft.
            hold.set()
            try:
                b.activate("[data-el=send]")
                deadline=monotonic()+5
                while not entered.is_set() and monotonic()<deadline: b.spin(.025)
                self.assertTrue(entered.is_set())
                interrupted()
                release.set()
                b.expect("q('draft').value==="+json.dumps(edited)+"&&!q('send').disabled&&"
                         "document.querySelector('#connection-title').textContent==='消息没有发出'",
                         "receipt from before second network change released plaintext")
            finally: release.set()
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)]*2)
            self.assertEqual(model(),())
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER),"same authorized thread on deliberate retry")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)]*3+[(SEND_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual(len(model()),1)
            expected=["电脑端追加的合成记录",edited,_ANSWER]
            self.assertEqual([r["text"] for r in self.app.history(self.shared)],expected)

            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled","explicit next editor")
            write("撤权后的草稿绝不送达")
            after=routes()
            interrupted()
            self.assertTrue(host.owner_controls.revoke(phone,self.shared,confirmed=True))
            b.activate("[data-el=send]")
            b.expect("q('draft').disabled&&!q('draft').value&&!q('question').textContent&&"
                     "document.querySelector('#connection-title').textContent==='这条草稿没有发出'",
                     "old draft after revoked exact scope escaped metadata-only refusal")
            self.assertEqual(routes(),after+[(BOOTSTRAP_ROUTE,403)])
            self.assertEqual(len(model()),1)
            self.assertEqual([r["text"] for r in self.app.history(self.shared)],expected)
            self.assertEqual([r["text"] for r in self.app.history(other)],["另一个会话的私有合成文字"])
            with lock:
                self.assertTrue(all(body=={} for route,_,body in wire if route==BOOTSTRAP_ROUTE))
                actual=[body for route,_,body in wire if route==SEND_ROUTE]
            self.assertEqual(len(actual),1)
            self.assertEqual((actual[0]["thread_id"],actual[0]["prompt"]),(self.shared,edited))


    def test_initial_draft_return(self):
        with ExitStack() as stack:
            other = self.app.new_thread("Unshared synthetic conversation")["id"]
            port, model = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(enabled=True, assistant=self.app,
                workbench=self.work, thread_id=self.shared, cert_file=self.cert, key_file=self.key,
                verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            emit, seen, lock = host._server._emit, [], Lock()
            drop, hold, entered, release = (Event() for _ in range(4))
            stack.callback(release.set)
            def observe(conn, route, reply, body):
                if route in (BOOTSTRAP_ROUTE, SEND_ROUTE, REPLY_ROUTE):
                    with lock:
                        seen.append((route, reply.status, json.loads(body)))
                if route == BOOTSTRAP_ROUTE and reply.status == 200:
                    if drop.is_set():
                        # The actual empty authorization request succeeded,
                        # but the browser cannot confirm its truncated receipt.
                        conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                        return
                    if hold.is_set():
                        hold.clear()
                        entered.set()
                        if not release.wait(8):
                            raise AssertionError("held scope receipt not released")
                return emit(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            def routes():
                with lock:
                    return [(route, status) for route, status, _ in seen]
            b = fixture.TouchWindow(stack, self.cert)
            b.size(320, 568)
            b.navigate(host.origin+"/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("(()=>{const e=document.querySelector('#invite');e.value="+json.dumps(invite.secret)+";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()})()")
            b.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "compare")
            comp = host.pairing.snapshot().comparison
            b.expect("document.querySelector('#comparison-code').textContent==="+json.dumps(comp.code), "comparison")
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title').textContent==='未获得续聊权限'", "no grant")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            b.activate("#connection-action")
            b.expect("!document.querySelector('[data-el=draft]').disabled&&document.querySelector('[data-el=draft]').getClientRects().length", "initial editor")
            original = "Synthetic first unsent draft"
            edited = "Edited after explicit empty scope check"
            def establish_page():
                b.act("""window.q=name=>document.querySelector('[data-el='+name+']');
                         window.lifecycle=[];document.addEventListener('visibilitychange',()=>lifecycle.push(document.visibilityState));""")
            def edit(value):
                b.act("(()=>{const e=q('draft');e.focus();e.value="+json.dumps(value)+
                      ";e.dispatchEvent(new Event('input',{bubbles:true}));})()")
                b.expect("q('draft').value==="+json.dumps(value)+"&&!q('send').disabled", "exact editable draft")
            establish_page()
            edit(original)
            gtk = CDLL("libgtk-3.so.0")
            hide = bind(gtk, "gtk_widget_hide", None, c_void_p)
            show = bind(gtk, "gtk_widget_show_all", None, c_void_p)
            # Script only the IME event sequence: there is no mobile OS IME
            # here. Scope paint and visibility changes use the real WebKit DOM
            # and GTK window, followed by real requests and durable history.
            def preedit(committed):
                full_text = committed + "，明天去济南"
                b.act("""(()=>{
                    const e=q('draft'); window.activeIME=e;
                    e.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
                    e.value=%s;e.setSelectionRange(e.value.length-2,e.value.length);
                    e.dispatchEvent(new InputEvent('input',
                        {bubbles:true,inputType:'insertCompositionText',data:'济南',isComposing:true}));
                })()""" % json.dumps(full_text))
                b.expect("q('send').disabled", "preedit mistakenly showed the committed draft as sendable")
                return full_text
            def commit_preedit(value):
                b.expect("q('draft')===activeIME&&q('draft').value==="+json.dumps(value)+
                         "&&q('draft').selectionStart===q('draft').value.length-2"+
                         "&&q('draft').selectionEnd===q('draft').value.length",
                         "scope repaint replaced the user's in-progress Chinese composition")
                b.act("activeIME.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'济南'}));"
                      "delete window.activeIME")
            def leave():
                hide(b.window)
                b.expect("document.hidden&&lifecycle.at(-1)==='hidden'", "actual native window hidden")
            def enter():
                show(b.window)
                bind(gtk, "gtk_window_present", None, c_void_p)(b.window)
                b.expect("!document.hidden&&lifecycle.at(-1)==='visible'", "actual native window shown")
            def pending(value):
                b.expect("q('draft').value==="+json.dumps(value)+"&&!q('draft').disabled&&"
                         "q('state').textContent==='发送前核对'&&"
                         "document.querySelector('.mc-shell').dataset.phase==='scope_pending'&&"
                         "getComputedStyle(document.querySelector('.mc-light')).backgroundColor==='rgb(138, 88, 31)'&&"
                         "document.querySelector('#connection-title').textContent==='连接待重新核对'",
                         "backgrounded draft advertised fresh readiness")

            original = preedit(original)
            before = routes()
            leave()
            enter()
            commit_preedit(original)
            pending(original)
            self.assertEqual(routes(), before)  # No foreground preflight or polling.
            self.assertEqual(len(model()), 0)

            drop.set()
            b.activate("[data-el=send]")
            try:
                b.expect("q('draft').value==="+json.dumps(original)+"&&!q('send').disabled&&"
                         "document.querySelector('#connection-title').textContent==='消息没有发出'",
                         "failed empty preflight discarded the unsent draft")
                self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200)])
                self.assertEqual(self.app.history(self.shared),[])
                self.assertEqual(len(model()),0)
            finally:
                drop.clear()
            b.spin(.2)
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200)])
            edit(edited)
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER), "exact explicit edited reply")
            self.assertEqual(routes(), before+[(BOOTSTRAP_ROUTE,200),(BOOTSTRAP_ROUTE,200),
                                               (SEND_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual(len(model()),1)
            expected=[("user",edited),("assistant",_ANSWER)]
            self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)

            # Continuing after an actual reply creates a new idle draft,
            # not a replay of the operation whose reply is on screen.
            def wait_held():
                deadline=monotonic()+5
                while not entered.is_set() and monotonic()<deadline:
                    b.spin(.025)
                self.assertTrue(entered.is_set())
            def hold_next():
                entered.clear()
                release.clear()
                hold.set()
            followup = "Synthetic second message after returning to this window"
            hold_next()
            before=routes()
            try:
                b.activate("[data-el=again]")
                wait_held()
                leave()
                enter()
                release.set()
                b.expect("q('draft').disabled&&q('reply').textContent==="+json.dumps(_ANSWER)+
                         "&&q('again').getClientRects().length&&!q('again').disabled&&"
                         "document.querySelector('#connection-title').textContent==='返回后请重新核对'",
                         "scope receipt minted before background opened an editor after returning")
                self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            finally:
                release.set()

            b.activate("[data-el=again]")
            b.expect("!q('draft').disabled&&q('previousReply').textContent==="+json.dumps(_ANSWER),
                     "explicit foreground continuation")
            edit(followup)
            followup = preedit(followup)
            before=routes()
            leave()
            enter()
            commit_preedit(followup)
            pending(followup)
            b.expect("!q('previousReply').textContent", "old reply was kept as a draft reference")
            self.assertEqual(routes(),before)
            hold_next()
            try:
                b.activate("[data-el=send]")
                wait_held()
                leave()
                enter()
                release.set()
                b.expect("!q('send').disabled&&q('draft').value==="+json.dumps(followup)+
                         "&&document.querySelector('#connection-title').textContent==='消息没有发出'",
                         "interrupted empty check sent the draft or lost the text")
                self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
                self.assertEqual(len(model()),1)
                self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)
            finally:
                release.set()
            b.activate("[data-el=send]")
            b.expect("q('reply').textContent==="+json.dumps(_ANSWER)+"&&q('again').getClientRects().length",
                     "manual follow-up after foreground scope check")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)]*2+[(SEND_ROUTE,200),(REPLY_ROUTE,200)])
            self.assertEqual(len(model()),2)
            expected.extend([("user",followup),("assistant",_ANSWER)])
            self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)

            # Actual new document on the same private link: pairing stays
            # valid, but no prior question, reply, editor or operation returns.
            before = routes()
            b.navigate(host.origin+"/mobile/chat/")
            b.expect("typeof window.q==='undefined'&&document.querySelector('#connection-title')?.textContent==='已核对当前会话'&&"
                     "document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length",
                     "fresh private page reconnect")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            establish_page()
            b.expect("!q('draft').value&&!q('question').textContent&&!q('reply').textContent&&!q('previousReply').textContent",
                     "old content reappeared on new document")
            edit(original)
            before=routes()
            leave()
            self.assertTrue(host.owner_controls.revoke(phone,self.shared, confirmed=True))
            enter()
            pending(original)
            self.assertEqual(routes(),before)
            b.activate("[data-el=send]")
            b.expect("q('draft').disabled&&!q('draft').value&&!q('question').textContent&&"
                     "document.querySelector('#connection-title').textContent==='这条草稿没有发出'",
                     "revoked fresh first-draft proof admitted SEND")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,403)])

            # Initial scope response minted before another real background
            # interval must also be retired even if it arrives after return.
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            before=routes()
            hold_next()
            try:
                b.activate("#connection-action")
                deadline=monotonic()+5
                while not entered.is_set() and monotonic()<deadline:
                    b.spin(.025)
                self.assertTrue(entered.is_set())
                leave()
                self.assertTrue(host.owner_controls.revoke(phone,self.shared,confirmed=True))
                enter()
                release.set()
                pending("")
                self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])
            finally:
                release.set()
            edit("Another synthetic unsent draft")
            b.activate("[data-el=send]")
            b.expect("q('draft').disabled&&!q('draft').value&&document.querySelector('#connection-title').textContent==='这条草稿没有发出'",
                     "late initial approval permitted a stale SEND")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200),(BOOTSTRAP_ROUTE,403)])

            # Disconnect must still scrub an uncommitted editor. A delayed
            # IME completion from its detached node cannot seed a new link.
            self.assertEqual(host.owner_controls.allow(phone,self.shared,confirmed=True).state,"allowed")
            b.activate("#connection-action")
            b.expect("!q('draft').disabled", "fresh link for explicit disconnect")
            edit("Discard this local draft")
            preedit("Discard this local draft")
            before=routes()
            b.activate("#connection-action")
            b.expect("q('draft').disabled&&!q('draft').value&&!activeIME.value&&!activeIME.isConnected",
                     "disconnect kept preedit or attached old editor")
            b.activate("#connection-action")
            b.expect("!q('draft').disabled&&!q('draft').value", "fresh empty editor")
            b.act("activeIME.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'济南'}));"
                  "delete window.activeIME")
            b.expect("!q('draft').value&&q('send').disabled", "retired edit leaked into the fresh link")
            self.assertEqual(routes(),before+[(BOOTSTRAP_ROUTE,200)])

            with lock:
                self.assertTrue(all(body=={} for route,_,body in seen if route==BOOTSTRAP_ROUTE))
                moves=[body for route,_,body in seen if route in (SEND_ROUTE,REPLY_ROUTE)]
            self.assertEqual(len(moves),4)
            self.assertTrue(all(body["thread_id"]==self.shared for body in moves))
            self.assertEqual([body["prompt"] for body in moves],[edited,edited,followup,followup])
            self.assertEqual(moves[0]["operation_id"],moves[1]["operation_id"])
            self.assertEqual(moves[2]["operation_id"],moves[3]["operation_id"])
            self.assertNotEqual(moves[0]["operation_id"],moves[2]["operation_id"])
            self.assertEqual(len(model()),2)
            self.assertEqual([(row["role"],row["text"]) for row in self.app.history(self.shared)],expected)
            self.assertEqual(self.app.history(other),[])
            print("ACTUAL_WEBKIT direct draft return: actual window hidden/visible; interrupted checks preserved draft or reply; no automatic probe or send; two explicit sends in one thread; cold page empty.",flush=True)
if __name__ == "__main__":
    unittest.main()
