"""Real ordinary WebKit follow-up completion and readback across SQLite restore."""
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import sqlite3
import socket
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_followup_completion_plan_webkit import FollowupCompletionPlan, FOLLOWUPS
from evidence.browser.check_followup_create_receipt_webkit import FollowupCreate
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class FollowupEpoch(FollowupCompletionPlan):
    def snapshot_copy(self):
        old=self.srv.assistant
        folder=Path(self.enterContext(TemporaryDirectory()))
        path=folder/"restored.sqlite"
        with old.store._lock,closing(sqlite3.connect(path)) as copied:
            old.store._db.backup(copied)
        store=AssistantStore(str(path))
        self.addCleanup(store.close)
        self.addCleanup(setattr,self.srv,"assistant",old)
        self.old,self.new=old,AssistantAPI(store,actions=None,file_watch=None)
        self.assertNotEqual(self.old._memory_create_epoch,self.new._memory_create_epoch)
        self.expected=old.store.alerts()
        self.assertEqual(len(self.expected),2)
        self.assertEqual(store.alerts(),self.expected)

    def seed(self):
        due=(datetime.now(timezone.utc)+timedelta(days=3)).isoformat()
        self.target,self.sibling=[self.api.request(FOLLOWUPS,{"text":"同名合成追踪","next_step":"核对预约","due_at":due})
                                  for _ in range(2)]
        self.srv.assistant.store.tick(due)
        self.poll()
        self.snapshot_copy()
        self.b.expect("document.querySelector('#alertCount').textContent==='(2)'","actual unread notices not shown")
        self.b.act("document.querySelector('#followupPanel').open=true;window.confirmCount=0;window.completeCount=0;"
                   "window.confirm=()=>{++window.confirmCount;return true};"
                   "const ordinaryComplete=completeFollowup;"
                   "completeFollowup=async(...args)=>{try{await ordinaryComplete(...args)}finally{++window.completeCount}}")
        self.target_button=self.button("followup",self.target["id"],"标为完成")
        self.sibling_button=self.button("followup",self.sibling["id"],"标为完成")

    def switch(self,poll=True):
        self.srv.assistant=self.new
        if poll:
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}",
                          "replacement service epoch not applied")

    def assert_current_open(self):
        self.b.expect("document.querySelector('#alertCount').textContent==='(2)'&&"+
                      "&&".join(f"state.followups.find(r=>r.id==={json.dumps(f['id'])})?.state==='open'"
                                for f in (self.target,self.sibling)),
                      "old completion hid a real restored unread notice or displayed its followup done")
        self.assertEqual(self.new.store.alerts(),self.expected)

    @contextmanager
    def capture(self):
        writes,statuses=[],[]
        original_handle,original_reply=AssistantAPI.handle,Handler.reply
        def handle(api,method,path,payload=None):
            if api in (self.old,self.new) and method=="POST" and path==FOLLOWUPS:
                writes.append((api._memory_create_epoch,dict(payload)))
            return original_handle(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==FOLLOWUPS:
                statuses.append(status)
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            yield writes,statuses

    def test_service_replaced_before_poll_refuses_epoch_bound_completion(self):
        self.seed()
        with self.capture() as (writes,statuses):
            self.switch(poll=False)
            self.b.act(f"{self.target_button}.click()")
            self.b.expect("window.completeCount===1","original completion callback did not settle")
            self.assertEqual(self.new.store.alerts(),self.expected,
                             "stale completion actually dismissed an unread restored notice")
            self.assertEqual(self.old.store.alerts(),self.expected)
            self.assertEqual(statuses,[400])
            self.assertEqual(writes,[(self.new._memory_create_epoch,
                {"id":self.target["id"],"complete":True,"epoch":self.old._memory_create_epoch})])
            self.poll();self.assert_current_open()
            self.b.expect("window.confirmCount===1", "unknown old completion unexpectedly requested a second confirmation")

    def test_old_button_after_observed_replacement_cannot_authorize_new_service(self):
        self.seed()
        with self.capture() as (writes,statuses):
            self.b.act(f"window.oldCompleteCard={self.target_button}")
            self.switch()
            self.b.act("window.oldCompleteCard.click()")
            self.b.expect("window.completeCount===1","old detached callback did not settle")
            self.assertEqual(writes,[],"old visible identity was silently rebound to restored service")
            self.assert_current_open()
            self.b.expect("window.confirmCount===0","retired card elicited an inappropriate confirmation")
            self.b.act(f"{self.target_button}.click()")
            self.b.expect("window.completeCount===2&&document.querySelector('#alertCount').textContent==='(1)'",
                          "fresh intentional completion did not update exact current notice")
            self.assertEqual(writes,[(self.new._memory_create_epoch,
                {"id":self.target["id"],"complete":True,"epoch":self.new._memory_create_epoch})])
            self.assertEqual(statuses,[200])
            self.assertEqual([a["reminder_id"] for a in self.new.store.alerts()],[self.sibling["reminder_id"]])
            self.assertEqual(self.old.store.alerts(),self.expected)

    def pending_create(self,mode):
        held,release=Event(),Event()
        reads,writes,read_statuses=[],[],[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==FOLLOWUPS and status==200 and "followup" in body:
                    writes.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(FOLLOWUPS+"/"):
                    read_statuses.append(status)
                    if status==200:reads.append(body)
                    if mode=="late" and status==200:
                        held.set()
                        if not release.wait(16):
                            raise AssertionError("old terminal exact read not released")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                FollowupCreate.fill(self)
                FollowupCreate.submit(self)
                self.b.expect("document.querySelector('#notice').textContent.includes('跟进保存未确认')&&"
                              "!document.querySelector('#followupForm button').disabled","actual lost create was not flagged")
                f=writes[0]["followup"]
                self.target=f
                self.sibling=self.api.request(FOLLOWUPS,{"text":f["text"],"next_step":f["next_step"],"due_at":f["due_at"]})
                self.srv.assistant.store.tick(f["due_at"])
                self.poll();self.snapshot_copy()
                if mode=="unobserved_read":
                    self.switch(poll=False)
                    self.api.request(FOLLOWUPS,{"id":f["id"],"complete":True})
                    self.assertEqual(self.old.store.followup_receipt(f["id"])["followup"]["state"],"open")
                    self.assertEqual(self.new.store.followup_receipt(f["id"])["followup"]["state"],"done")
                    # The page still sees the old epoch. An exact lookup of
                    # the old ID must reject the different current service.
                    FollowupCreate.check(self)
                    self.b.expect("!document.querySelector('#followupReviewCheck').disabled",
                                  "epoch-bound exact read did not return")
                    self.b.expect("!document.querySelector('#followupReviewPending').hidden&&createdFollowups.size===0",
                                  "exact read claimed another service's terminal receipt")
                    self.assertEqual(read_statuses,[400])
                    self.assertEqual(reads,[])
                    # Scoped path keeps the exact old read's browser
                    # Fetch Metadata boundary; same-site is not same-origin.
                    current_path=FOLLOWUPS+"/"+f["id"]+"/epoch/"+self.new._memory_create_epoch
                    with closing(HTTPConnection("127.0.0.1",self.srv.server_port,timeout=3)) as conn:
                        conn.request("GET",current_path,headers={"Sec-Fetch-Site":"same-site"})
                        response=conn.getresponse()
                        self.assertEqual(response.status,403);response.read()
                    self.assertEqual(len(writes),1)
                    self.assertEqual(self.old.store.alerts(),self.expected)
                    return
                self.api.request(FOLLOWUPS,{"id":f["id"],"complete":True})
                self.poll()
                # Actual terminal receipt from old SQLite; no fabricated rows.
                if mode=="cached":
                    self.drop.set()
                    FollowupCreate.check(self)
                    self.b.expect("document.querySelector('#followupReviewPending').hidden&&createdFollowups.size===1",
                                  "old terminal pair was not retained while ordinary list unavailable")
                    self.assertEqual(len(self.old.store.alerts()),1)
                    self.drop.clear();self.switch()
                    self.assert_current_open()
                    self.b.expect("createdFollowups.size===0","old confirmed pair retained in replacement scope")
                else:
                    FollowupCreate.check(self)
                    self.held(held)
                    self.switch()
                    self.assert_current_open()
                    self.drop.set();release.set()
                    self.b.expect("!document.querySelector('#followupReviewCheck').disabled","old exact read did not settle")
                    self.assert_current_open()
                    self.b.expect("!document.querySelector('#followupReviewPending').hidden&&createdFollowups.size===0",
                                  "old exact read cleared unknown pointer or imported old terminal receipt")
                    self.drop.clear()
                    # Browser.navigate is asynchronous. The retiring page
                    # already satisfied the old ready/pointer predicate.
                    self.b.act("window.retiringFollowupPage=true")
                    self.b.expect("window.retiringFollowupPage===true","old document witness not armed")
                    self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                    self.b.expect("window.retiringFollowupPage!==true&&state.ready&&window.testPoll&&"
                                  "document.querySelector('#send:not(:disabled)')&&"
                                  "document.querySelector('#followupReviewPending:not([hidden])')&&"
                                  f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}&&"
                                  f"followupPointer?.epoch==={json.dumps(self.old._memory_create_epoch)}",
                                  "fresh document did not retain original scoped review pointer")
                    FollowupCreate.check(self)
                    self.b.expect("document.querySelector('#notice').textContent.includes('本机服务已变化')&&"
                                  "document.querySelector('#followupReviewStatus').textContent.includes('当前记录不能确认原跟进保存')",
                                  "reloaded old pointer gained authority to confirm current service's record")
                    self.assert_current_open()
                self.assertEqual(len(writes),1)
                self.assertEqual(len(reads),1)
            finally:
                release.set();self.drop.clear()

    def test_old_cached_terminal_pair_must_not_mask_restored_followup_or_alert(self):
        self.pending_create("cached")

    def test_delayed_old_exact_pair_read_cannot_settle_new_service(self):
        self.pending_create("late")

    def test_unobserved_replacement_refuses_exact_pair_read(self):
        self.pending_create("unobserved_read")


if __name__=="__main__":
    private_display()
    names=("test_service_replaced_before_poll_refuses_epoch_bound_completion",
           "test_old_button_after_observed_replacement_cannot_authorize_new_service",
           "test_old_cached_terminal_pair_must_not_mask_restored_followup_or_alert",
           "test_delayed_old_exact_pair_read_cannot_settle_new_service",
           "test_unobserved_replacement_refuses_exact_pair_read")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(FollowupEpoch(n) for n in names)).wasSuccessful())
