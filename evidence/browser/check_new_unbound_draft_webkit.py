"""Owner-local ordinary unbound draft, actual private WebKit/HTTP/SQLite.

No model, external network or device. Run first-unbound-draft.
"""
import json
from contextlib import contextmanager
from threading import Event
from time import monotonic
from unittest import TestCase,main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from server import Handler

ROUTE=BASE+"/first-offline-turn"
DRAFT="  合成新草稿  \n"
OLD="  旧会话草稿  \n"
NEXT="后续编辑"


class NewUnboundDraft(TestCase):
    setUp=fixture.DashboardPollWebKit.setUp
    held=fixture.DashboardPollWebKit.held

    def draft(self,raw):
        self.b.act("$('prompt').value="+json.dumps(raw)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').focus()")
        self.b.expect("$('prompt').value==="+json.dumps(raw),"exact raw editor")

    def select(self,ident):
        self.b.act("document.querySelector('[data-thread-id="+json.dumps(ident)+"]').click()")
        self.b.expect("active==="+json.dumps(ident)+"&&!sending","explicit exact existing thread")

    def new(self):
        self.b.expect("$('newDraft')&&!$('newDraft').hidden&&!$('newDraft').disabled","explicit new/return draft unavailable")
        self.b.act("$('newDraft').focus()")
        self.b.expect("document.activeElement===$('newDraft')","real accessible control")
        keypress(self.b,0xff0d)
        self.b.expect("active===null&&document.activeElement===$('prompt')&&$('messages').querySelectorAll('.bubble').length===0",
                      "new composer unexpectedly bound old history or lost focus")

    def siblings(self):
        a,b=(self.api.request(BASE+"/threads",{"title":DRAFT.strip()})["id"] for _ in range(2))
        for ident,value in ((a,"First existing synthetic transcript"),(b,"Second existing synthetic transcript")):
            self.srv.assistant.store.append(ident,"user",value)
        self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
        self.b.expect("window.done","real list applied")
        self.select(a)
        self.b.expect("$('messages').textContent.includes('First existing synthetic transcript')","source history loaded")
        return a,b

    @contextmanager
    def wire(self, fault=None):
        handle,reply=AssistantAPI.handle,Handler.reply
        posts,reads,receipts=[],[],[]
        def observed(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST":posts.append((path,dict(payload)))
                elif method=="GET":reads.append(path)
            return handle(api,method,path,payload)
        def edge(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST":
                receipts.append((h.path,status,body))
                if fault:status,body=fault(h.path,status,body)
            return reply(h,status,body,html)
        self.release.set() # release old ordinary turn fixture; no response is fabricated.
        with patch.object(AssistantAPI,"handle",observed),patch.object(Handler,"reply",edge),patch.object(AssistantAPI,"_model_response",side_effect=AssertionError("no inference")) as model:
            yield posts,reads,receipts
            model.assert_not_called()

    def test_explicit_unbound_draft_is_read_only_and_distinct_from_same_title_threads(self):
        a,b=self.siblings()
        self.draft(OLD)
        with self.wire() as (posts,reads,receipts):
            self.new()
            self.b.expect("$('prompt').value===''&&!$('firstOfflineSend').hidden","new composer should be fresh and eligible")
            self.draft(DRAFT)
            self.select(b)
            self.b.expect("$('prompt').value===''","unbound draft leaked into other same-name thread")
            self.draft(NEXT)
            self.select(a)
            self.b.expect("$('prompt').value==="+json.dumps(OLD),"source draft lost")
            self.new()
            self.b.expect("$('prompt').value==="+json.dumps(DRAFT),"return draft altered")
            self.assertEqual(posts,[])
            self.assertEqual(len(self.api.request(BASE)["threads"]),2)
            # No passive overview can select the earlier history or erase draft.
            self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
            self.b.expect("window.done&&active===null&&$('prompt').value==="+json.dumps(DRAFT),"poll stole new composer")
            start=monotonic();self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!active&&!sending&&document.querySelector('#messages .human p')", "first reply")
            self.b.expect("$('messages').textContent.includes("+json.dumps(DRAFT.strip())+")&&$('prompt').value===''",
                          "new thread receipt unavailable")
            self.assertLessEqual(monotonic()-start,5,"first offline receipt exceeded unchanged 5s")
            self.assertEqual([p for p,_ in posts],[ROUTE])
            result=receipts[0][2]["thread"]["id"]
            self.assertNotIn(result,(a,b))
            self.assertEqual([r["text"] for r in self.srv.assistant.store.history(result) if r["role"]=="user"],[DRAFT.strip()])
            self.select(b);self.b.expect("$('prompt').value==="+json.dumps(NEXT),"same-name second draft lost")
            self.new();self.b.expect("$('prompt').value===''", "sent draft resurrected")
            self.assertEqual([p for p,_ in posts],[ROUTE])


    def test_pending_offline_return_keeps_exact_gate_and_read_settles_only_once(self):
        a,b=self.siblings()
        self.draft(OLD)
        def lost(path,status,body):
            return (503,{"error":"lost committed receipt"}) if path==ROUTE else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending&&$('send').disabled","first unknown did not block")
            self.draft(NEXT)
            self.select(b);self.draft(OLD)
            self.b.expect("$('newDraft').textContent.includes('核对')","old chat did not offer exact original recovery")
            self.new()
            self.b.expect("$('prompt').value==="+json.dumps(NEXT)+"&&$('send').disabled&&$('firstOfflineSend').hidden",
                          "return escaped original operation gate or lost later draft")
            self.b.act("$('send').click();$('firstOfflineSend').click()")
            ctrl_enter(self.b.view);self.b.spin(.12)
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("!firstOfflinePending&&!!active&&!sending&&$('prompt').value==="+json.dumps(NEXT),
                          "exact read did not recover new thread with later draft")
            doc=receipts[0][2];req=posts[0][1]
            self.assertEqual([p for p in reads if p.startswith(ROUTE+"/")],[ROUTE+"/"+req["epoch"]+"/"+req["operation_id"]])
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.assertEqual(len(self.srv.assistant.store.history(doc["thread"]["id"])),2)
            self.select(b);self.b.expect("$('prompt').value==="+json.dumps(OLD),"other historical draft changed")

    def test_read_from_other_thread_never_resurrects_original_draft(self):
        a,b=self.siblings()
        def lost(path,status,body):
            return (503,{"error":"lost committed receipt"}) if path==ROUTE else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending","unknown reply")
            self.select(b);self.draft(OLD)
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("!firstOfflinePending&&active==="+json.dumps(b)+"&&$('prompt').value==="+json.dumps(OLD),
                          "readback changed unrelated selected chat or raw")
            self.new();self.b.expect("$('prompt').value===''", "committed draft resurrected after external readback")
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.assertEqual(len([p for p in reads if p.startswith(ROUTE+"/")]),1)
            self.assertEqual(len(self.srv.assistant.store.history(receipts[0][2]["thread"]["id"])),2)

    def test_verified_elsewhere_with_later_edits_requires_deliberate_destination(self):
        a,b=self.siblings()
        def lost(path,status,body):
            return (503,{"error":"lost committed receipt"}) if path==ROUTE else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending","unknown reply")
            self.draft(NEXT)
            self.select(b);self.draft(OLD)
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("!firstOfflinePending&&active==="+json.dumps(b)+"&&$('prompt').value==="+json.dumps(OLD),
                          "readback disturbed unrelated selected chat")
            self.new()
            self.b.expect("$('send').disabled&&$('firstOfflineSend').hidden&&$('newDraftInfo').textContent.includes('原离线消息已保存')&&"+
                          "$('prompt').value==="+json.dumps(NEXT),"late verified receipt did not guard possible continuation draft")
            ctrl_enter(self.b.view);self.b.spin(.12)
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.b.act("$('title').value='Chosen separate destination';$('newForm').querySelector('button').click()")
            self.b.expect("!!active&&!threadBusy&&!$('send').disabled&&$('prompt').value==="+json.dumps(NEXT),
                          "manual destination did not release guarded later edits")
            self.assertEqual([p for p,_ in posts],[ROUTE,BASE+"/threads"])
            self.assertEqual(self.srv.assistant.store.history(receipts[-1][2]["id"]),[])

    def test_receipt_arrives_during_later_unbound_visit_never_switches_or_releases_edits(self):
        a,b=self.siblings()
        def lost(path,status,body):
            return (503,{"error":"lost committed receipt"}) if path==ROUTE else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending","unknown reply")
            self.draft(NEXT);self.select(b)
            real=Handler.reply
            entered,release=Event(),Event()
            def hold(h,status,body,html=False):
                if h.server is self.srv and h.command=="GET" and h.path.startswith(ROUTE+"/"):
                    entered.set()
                    if not release.wait(15):raise AssertionError("held exact read not released")
                return real(h,status,body,html)
            with patch.object(Handler,"reply",hold):
                try:
                    self.b.act("$('firstOfflineCheck').click()");self.held(entered)
                    self.new();self.draft(NEXT+"  ")
                    release.set()
                    self.b.expect("!firstOfflinePending&&active===null&&$('send').disabled&&"+
                                  "$('prompt').value==="+json.dumps(NEXT+"  ")+"&&"+
                                  "$('newDraftInfo').textContent.includes('原离线消息已保存')",
                                  "late receipt bound later visit or failed to preserve/guard edited draft")
                    self.assertEqual([p for p,_ in posts],[ROUTE])
                finally:release.set()

    def test_unknown_atomic_abandon_from_history_keeps_draft_guard(self):
        a,b=self.siblings()
        def lost(path,status,body):
            return (503,{"error":"lost committed receipt"}) if path==ROUTE else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT)
            self.b.act("$('firstOfflineSend').click()")
            self.b.expect("!!firstOfflinePending&&!sending","unknown reply")
            self.select(b);self.draft(OLD)
            self.b.act("$('firstOfflineLeaveDetails').open=true;$('firstOfflineLeave').click()")
            self.b.expect("!firstOfflinePending&&active==="+json.dumps(b)+"&&$('prompt').value==="+json.dumps(OLD),
                          "explicit abandon changed unrelated history")
            self.new()
            self.b.expect("$('send').disabled&&$('firstOfflineSend').hidden&&!$('firstOfflineAbandonHelp').hidden&&"+
                          "$('prompt').value==="+json.dumps(DRAFT),"abandon from history bypassed original gate")
            self.b.act("$('send').click();$('firstOfflineSend').click()");ctrl_enter(self.b.view);self.b.spin(.12)
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(len(self.api.request(BASE)["threads"]),3)
            self.select(a);self.new()
            self.b.expect("$('send').disabled&&$('prompt').value==="+json.dumps(DRAFT),"navigate A→new cleared guard")
            self.b.act("$('title').value='Chosen manual destination';$('newForm').querySelector('button').click()")
            self.b.expect("!!active&&!threadBusy&&!$('send').disabled&&$('prompt').value==="+json.dumps(DRAFT),
                          "explicit manual create did not release protected draft")
            self.assertEqual([p for p,_ in posts],[ROUTE,BASE+"/threads"])
            self.assertEqual(len(self.srv.assistant.store.history(receipts[-1][2]["id"])),0)

    def test_legacy_unknown_create_gate_survives_navigation_and_retains_draft(self):
        a,b=self.siblings()
        def lost(path,status,body):
            return (503,{"error":"lost real create receipt"}) if path==BASE+"/threads" else (status,body)
        with self.wire(lost) as (posts,reads,receipts):
            self.new();self.draft(DRAFT);ctrl_enter(self.b.view)
            self.b.expect("!sending&&active===null&&$('send').disabled&&!$('createReceiptHelp').hidden",
                          "legacy unknown first create did not hold output")
            self.select(b);self.b.expect("$('prompt').value===''", "legacy uncertain draft leaked")
            self.new();self.b.expect("$('send').disabled&&$('firstOfflineSend').hidden&&"+
                                     "$('prompt').value==="+json.dumps(DRAFT),
                                     "legacy unknown gate lost on return")
            ctrl_enter(self.b.view);self.b.spin(.12)
            self.assertEqual([p for p,_ in posts],[BASE+"/threads"])
            self.assertEqual(self.srv.assistant.store.history(receipts[0][2]["id"]),[])
            self.assertEqual(len(self.api.request(BASE)["threads"]),3)

    def test_ordinary_explicit_send_still_reviews_action_without_auto_approval(self):
        a,b=self.siblings()
        raw="  记个跟进：合成记录；下一步：整理笔记  "
        with self.wire() as (posts,reads,receipts):
            self.new();self.draft(raw);ctrl_enter(self.b.view)
            self.b.expect("!!active&&!sending&&!!$('proposalList').querySelector('button')&&$('prompt').value===''",
                          "ordinary keyboard send must produce original pending review")
            [create,proposal]=posts
            self.assertEqual(create[0],BASE+"/threads")
            created=receipts[0][2]["id"]
            self.assertEqual(proposal[0],BASE+"/threads/"+created+"/proposals")
            self.assertEqual(receipts[-1][2]["status"],"proposal")
            self.assertEqual(self.api.request(BASE)["followups"],[])
            self.new()
            self.b.expect("$('proposalTray').hidden&&$('messages').querySelectorAll('.bubble').length===0",
                          "old proposal or history leaked into new composer")
            self.select(created)
            self.b.expect("!$('proposalTray').hidden&&!!$('proposalList').querySelector('button')",
                          "pending proposal was not recovered in exact old thread")
            self.assertEqual(len(posts),2)
            self.assertEqual(self.api.request(BASE)["followups"],[])

    def test_late_history_response_cannot_replace_explicit_new_composer(self):
        a,b=self.siblings()
        real=Handler.reply
        entered,release=Event(),Event()
        def hold(h,status,body,html=False):
            if h.server is self.srv and h.command=="GET" and h.path==BASE+"/threads/"+b and status==200:
                entered.set()
                if not release.wait(15):raise AssertionError("held history not released")
            return real(h,status,body,html)
        with self.wire() as (posts,reads,receipts),patch.object(Handler,"reply",hold):
            try:
                self.select(b);self.held(entered)
                self.new();self.draft(DRAFT);release.set();self.b.spin(.4)
                self.b.expect("active===null&&$('prompt').value==="+json.dumps(DRAFT)+"&&"+
                              "$('messages').querySelectorAll('.bubble').length===0",
                              "delayed history replaced intentional new draft")
                self.assertEqual(posts,[])
            finally:release.set()

if __name__=="__main__":
    private_display()
    main(verbosity=2)
