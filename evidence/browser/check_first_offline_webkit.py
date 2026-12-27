"""Explicit offline first send, real owner WebKit/HTTP/SQLite in a private netns.

No model, network destinations, device data, automatic retry or five-second
budget extension. Run evidence/mobile/run_webkit_relay_draft.sh first-offline-web.
"""
import json
from contextlib import contextmanager
from threading import Event
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display, ctrl_enter
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from server import Handler

ROUTE = BASE + "/first-offline-turn"
RAW = "  独立合成草稿  \n"
NEW = RAW + "后续编辑"


class FirstOffline(TestCase):
    setUp = dashboard.DashboardPollWebKit.setUp
    held = dashboard.DashboardPollWebKit.held

    def draft(self, text=RAW):
        self.b.act("$('prompt').value="+json.dumps(text)+";$('prompt').dispatchEvent(new Event('input'))")
        self.b.expect("$('prompt').value==="+json.dumps(text), "exact editable draft")

    def start(self):
        self.b.expect("document.querySelector('#firstOfflineSend:not([hidden]):not([disabled])')",
                      "explicit offline-only entry is missing from the ordinary no-thread composer")
        self.b.act("$('firstOfflineSend').focus();$('firstOfflineSend').click()")

    @contextmanager
    def wire(self, *, alter=lambda status, body:(status,body), hold=False):
        handle,reply = AssistantAPI.handle,Handler.reply
        arrived,release=Event(),Event()
        posts,checks,receipts=[],[],[]
        def observed(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST": posts.append((path,dict(payload)))
                elif path.startswith(ROUTE+"/"):checks.append(path)
            return handle(api,method,path,payload)
        def edge(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and h.path==ROUTE:
                receipts.append((status,body));arrived.set()
                if hold and not release.wait(16): raise AssertionError("real committed response not released")
                status,body=alter(status,body)
            return reply(h,status,body,html)
        with patch.object(AssistantAPI,"handle",observed),patch.object(Handler,"reply",edge), \
             patch.object(AssistantAPI,"_model_response",side_effect=AssertionError("no model")) as model:
            try:yield posts,checks,receipts,arrived,release
            finally:release.set()
            model.assert_not_called()

    def test_one_commit_and_receipt_under_five_seconds(self):
        self.draft()
        with self.wire() as (posts,checks,receipts,_,__):
            # Traverse the real browser order from the stock editor. Do not infer
            # it from getClientRects: closed details may retain child rectangles.
            self.b.act("$('prompt').focus()");self.b.expect("document.activeElement===$('prompt')","stock editor focus")
            stops=[]
            for i in range(24):
                keypress(self.b,0xff09)
                token=f"r79focus{i}:"
                self.b.act("document.title="+json.dumps(token)+"+(document.activeElement.id||document.activeElement.tagName)")
                until=monotonic()+1
                while monotonic()<until:
                    self.b.spin(.015)
                    value=(self.b._title(self.b.view) or b'').decode()
                    if value.startswith(token):break
                self.assertTrue(value.startswith(token),"no fresh actual tab observation")
                stops.append(value[len(token):])
                if stops[-1]=="firstOfflineSend":break
            self.assertEqual(stops[-1],"firstOfflineSend","reachable tab stops: "+repr(stops))
            started=monotonic();keypress(self.b,0xff0d)
            self.b.expect("!!active&&!sending&&document.querySelector('#messages .human p')?.textContent==="+
                          json.dumps(RAW.strip())+"&&$('prompt').value===''", "actual first saved pair appears")
            elapsed=monotonic()-started
            self.assertLessEqual(elapsed,5,"real first receipt exceeded original 5s bound")
            print(f"REAL_EXPLICIT_FIRST_RECEIPT {elapsed:.3f}s (5.000s bound)")
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(checks,[])
            self.assertEqual([s for s,_ in receipts],[200])
            (row,)=self.api.request(BASE)["threads"]
            op=posts[0][1]["operation_id"].replace("-","")
            self.assertEqual(row["id"], op[:12]+"8"+op[13:])
            self.assertEqual([r["role"] for r in self.srv.assistant.store.history(row["id"])],["user","assistant"])
            self.b.expect("$('firstOfflineSend').hidden","ordinary active thread must not expose first send")

    def test_post_commit_loss_preserves_later_draft_and_get_is_exact_manual_only(self):
        self.draft()
        with self.wire(hold=True,alter=lambda status,body:(503,{"error":"synthetic lost committed receipt"})) as (posts,reads,receipts,entered,release):
            self.start();self.held(entered)
            self.draft(NEW)
            self.b.act("$('prompt').focus();$('prompt').setSelectionRange(2,2)")
            release.set()
            self.b.expect("!sending&&active===null&&!$('firstOfflineRecovery').hidden&&$('send').disabled&&"
                          "$('prompt').value==="+json.dumps(NEW),"unknown receipt did not protect changed editor")
            self.b.act("$('firstOfflineDetails').open=true")
            self.b.expect("$('firstOfflineOriginal').textContent==="+json.dumps(RAW),"exact raw not recoverable")
            ctrl_enter(self.b.view);self.b.spin(.15)
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            [(_status,actual)]=receipts
            self.assertEqual(len(self.srv.assistant.store.history(actual["thread"]["id"])),2)
            # Every malformed receipt below originates from the actually committed
            # pair; a read with wrong order, update time, or ambiguous extra fields
            # must be withheld even when the original op/thread/text all match.
            real=Handler.reply
            alternatives=(
                lambda b:{**b,"messages":list(reversed(b["messages"]))},
                lambda b:{**b,"turn":{**b["turn"],"updated_at":"2000-01-01T00:00:00.000000+00:00"}},
                lambda b:{**b,"unexpected":True},
                lambda b:{**b,"thread":{**b["thread"],"unexpected":True}},
            )
            for i,mutate in enumerate(alternatives,1):
                def wrong(h,status,body,html=False):
                    if h.server is self.srv and h.command=="GET" and h.path.startswith(ROUTE+"/") and status==200:
                        body=mutate(body)
                    return real(h,status,body,html)
                with patch.object(Handler,"reply",wrong):
                    self.b.act("$('firstOfflineCheck').click()")
                    self.b.expect("firstOfflinePending?.busy===null&&$('send').disabled&&active===null",
                                  "wrong read unexpectedly bound history")
                    self.assertEqual(len(reads),i)
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("!!active&&!sending&&$('firstOfflineRecovery').hidden&&$('prompt').value==="+
                          json.dumps(NEW)+"&&document.querySelector('#messages .human p')?.textContent==="+
                          json.dumps(RAW.strip()),"matching read did not restore exact receipt beside changed draft")
            op=posts[0][1];self.assertEqual(reads,[ROUTE+"/"+op["epoch"]+"/"+op["operation_id"]]*(len(alternatives)+1))
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.assertEqual(len(self.api.request(BASE)["threads"]),1)

    def test_action_is_not_eligible_and_never_falls_back_automatically(self):
        raw="  记个跟进：合成记录；下一步：整理笔记  "
        self.draft(raw)
        with self.wire() as (posts,reads,receipts,_,__):
            self.start()
            self.b.expect("!sending&&active===null&&!$('send').disabled&&$('firstOfflineRecovery').hidden&&"
                          "$('notice').textContent.includes('未写入')&&$('prompt').value==="+json.dumps(raw),
                          "verified no-write did not leave original input for explicit ordinary send")
            self.assertEqual(receipts[0][1]["status"],"not_eligible")
            self.assertEqual(self.api.request(BASE)["threads"],[])
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            self.b.act("$('send').click()")
            self.b.expect("!!active&&!sending&&!!$('proposalList').querySelector('button')",
                          "subsequent explicit normal Send must produce proposal rather than chat")
            self.assertEqual([p for p,_ in posts],[ROUTE,BASE+"/threads",BASE+"/threads/"+
                             self.api.request(BASE)["threads"][0]["id"]+"/proposals"])

    def test_no_write_preserves_both_drafts_when_editing_waiting_for_classification(self):
        raw="  记个跟进：合成记录；下一步：整理笔记  "
        self.draft(raw)
        with self.wire(hold=True) as (posts,reads,_,entered,release):
            self.start();self.held(entered)
            self.draft(NEW)
            self.b.act("$('memPanel').open=true;$('memText').focus()")
            release.set()
            self.b.expect("!sending&&active===null&&$('send').disabled&&!$('firstCreateRecovery').hidden&&"
                          "document.activeElement===$('memText')&&$('prompt').value==="+json.dumps(NEW),
                          "late no-write clobbered new draft/focus or exposed old write")
            self.b.act("$('firstCreateRecoveryDetails').open=true")
            self.b.expect("$('firstCreateRecoveryText').value==="+json.dumps(raw),"original changed during no-write")
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            self.assertEqual(self.api.request(BASE)["threads"],[])

    def test_recovery_in_other_conversation_never_rebinds_or_clears_its_draft(self):
        sibling=self.api.request(BASE+"/threads",{"title":RAW.strip()})
        self.srv.assistant.store.append(sibling["id"],"user","earlier synthetic history")
        self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
        self.b.expect("window.done&&active===null","sibling must not be autoselected by a later overview")
        self.draft()
        with self.wire(alter=lambda _,d:(503,{"error":"synthetic lost response"})) as (posts,reads,_,__,___):
            self.start()
            self.b.expect("!!firstOfflinePending&&!sending&&$('send').disabled","first receipt not withheld")
            self.b.act("document.querySelector('[data-thread-id=\""+sibling["id"]+"\"]').click()")
            self.b.expect("active==="+json.dumps(sibling["id"])+"&&$('prompt').value===''",
                          "the uncertain original was moved into another conversation")
            self.draft(NEW)
            self.b.act("$('firstOfflineCheck').click()")
            self.b.expect("firstOfflinePending===null&&active==="+json.dumps(sibling["id"])+
                          "&&$('messages').textContent.includes('earlier synthetic history')&&$('prompt').value==="+
                          json.dumps(NEW),"readback changed a different selected conversation/draft")
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(len(reads),1)
            self.assertEqual([r["text"] for r in self.srv.assistant.store.history(sibling["id"])],["earlier synthetic history"])

    def test_forged_no_write_after_commit_never_unlocks_fallback(self):
        def bad(_status,body):
            return 200,{"status":"not_eligible","no_write":True,"operation_id":"wrong",
                        "thread_id":body["thread"]["id"],"epoch":body["epoch"]}
        self.draft()
        with self.wire(alter=bad) as (posts,reads,receipts,_,__):
            self.start()
            self.b.expect("!!firstOfflinePending&&!sending&&active===null&&$('send').disabled&&"
                          "$('prompt').value==="+json.dumps(RAW),"forged no-write enabled another send")
            self.b.act("$('send').click();$('firstOfflineSend').click()");ctrl_enter(self.b.view);self.b.spin(.1)
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            self.assertEqual(len(self.srv.assistant.store.history(receipts[0][1]["thread"]["id"])),2)

    def test_changed_service_epoch_requires_manual_abandon_but_never_traps_new_work(self):
        self.draft()
        with self.wire(alter=lambda _,d:(503,{"error":"synthetic lost receipt"})) as (posts,reads,_,__,___):
            self.start()
            self.b.expect("!!firstOfflinePending&&!sending","receipt must be unknown")
            self.draft(NEW)
            # A different synthetic service overview with no rows cannot prove
            # the old write did not commit. Returning to the original overview
            # does not rehabilitate a previously invalidated pointer, either.
            original=Handler.reply
            def moved(h,status,body,html=False):
                if h.server is self.srv and h.command=="GET" and h.path==BASE and status==200:
                    body={**body,"threads":[],"memory_create_epoch":"0"*32}
                return original(h,status,body,html)
            for altered in (True,False):
                with patch.object(Handler,"reply",moved if altered else original):
                    self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
                    self.b.expect("window.done&&$('firstOfflineCheck').disabled&&$('firstOfflineStatus').textContent.includes('服务已变化')",
                                  "fresh or replayed overview unlocked a stale receipt")
            self.b.act("$('firstOfflineCheck').click();$('firstOfflineLeave').click()")
            self.b.expect("!!firstOfflinePending&&$('send').disabled","one hidden click must not release")
            self.b.act("$('firstOfflineLeaveDetails').querySelector('summary').click();$('firstOfflineLeave').click()")
            self.b.expect("firstOfflinePending===null&&$('send').disabled&&active===null&&!$('firstOfflineAbandonHelp').hidden&&$('createReceiptHelp').hidden&&$('prompt').value==="+
                          json.dumps(NEW)+"&&$('notice').textContent.includes('仍未确认')","abandon did not preserve changed draft and destination guard")
            self.b.act("$('send').click();$('firstOfflineSend').click();$('prompt').focus()")
            ctrl_enter(self.b.view);self.b.spin(.15)
            self.b.expect("$('notice').textContent.includes('可能已保存')&&$('send').disabled&&$('firstOfflineSend').hidden",
                          "implicit send bypassed abandoned destination guard")
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            self.assertEqual(len(self.api.request(BASE)["threads"]),1)
            self.b.act("$('title').value='Explicit new destination';$('newForm').querySelector('button').click()")
            self.b.expect("!!active&&!threadBusy&&!$('send').disabled&&$('firstOfflineAbandonHelp').hidden&&"+
                          "$('prompt').value==="+json.dumps(NEW),"deliberate new destination did not release changed draft")
            self.assertEqual([p for p,_ in posts],[ROUTE,BASE+"/threads"]);self.assertEqual(reads,[])

    def test_abandon_keeps_exact_original_until_explicit_destination(self):
        self.draft()
        with self.wire(alter=lambda _,d:(503,{"error":"synthetic lost receipt"})) as (posts,reads,receipts,_,__):
            self.start()
            self.b.expect("!!firstOfflinePending&&!sending&&$('send').disabled","receipt must be unknown")
            self.b.act("$('firstOfflineLeaveDetails').open=true;$('firstOfflineLeave').click()")
            self.b.expect("firstOfflinePending===null&&$('send').disabled&&!$('firstOfflineAbandonHelp').hidden&&"+
                          "$('prompt').value==="+json.dumps(RAW),"abandon erased exact original")
            self.assertEqual([p for p,_ in posts],[ROUTE]);self.assertEqual(reads,[])
            self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
            self.b.expect("window.done&&$('send').disabled&&active===null","passive overview released abandoned first send")
            self.b.act("document.querySelector('[data-thread-id=\""+receipts[0][1]["thread"]["id"]+"\"]').click()")
            self.b.expect("!!active&&!$('send').disabled&&$('firstOfflineAbandonHelp').hidden&&"+
                          "$('messages').textContent.includes("+json.dumps(RAW.strip())+")&&$('prompt').value==="+
                          json.dumps(RAW),"explicit selected history/draft unavailable")
            self.assertEqual([p for p,_ in posts],[ROUTE])
            self.assertEqual(len(self.api.request(BASE)["threads"]),1)

    def test_missing_model_state_and_legacy_overview_do_not_offer_entry(self):
        real=Handler.reply
        omit=["model_enabled"]
        def omit_key(h,status,body,html=False):
            if h.server is self.srv and h.command=="GET" and h.path==BASE and status==200:
                body={k:v for k,v in body.items() if k!=omit[0]}
            return real(h,status,body,html)
        self.draft()
        with self.wire() as (posts,reads,_,__,___),patch.object(Handler,"reply",omit_key):
            for key in ("model_enabled","first_offline_turn_enabled","turn_resume_enabled",
                        "chat_proposals_enabled","threads","memory_create_epoch"):
                omit[0]=key
                self.b.act("window.done=false;window.testPoll().then(()=>window.done=true)")
                self.b.expect("window.done===true&&$('firstOfflineSend').hidden", "missing "+key+" enabled atomic send")
                self.b.act("$('firstOfflineSend').click()");self.b.spin(.03)
            self.assertEqual(posts,[]);self.assertEqual(reads,[])


if __name__=="__main__":
    private_display()
    main(verbosity=2)
