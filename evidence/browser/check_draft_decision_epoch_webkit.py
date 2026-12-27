"""Old actual draft decision receipt vs a separately owned cloned workspace.

Private WebKit, two disposable SQLite files and real loopback service
responses. The overview replacement is a deliberate fixture at the original
URL; neither service, database nor browser is a user's environment.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE
from desktop import ClientError
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_task_alerts import running_httpd


class DraftDecisionEpoch(TestCase):
    setUp=DashboardPollWebKit.setUp
    held=DashboardPollWebKit.held
    poll=InlineEvidenceRefresh.poll

    def setup_pair(self):
        row=self.api.request(BASE+"/drafts",{"text":"同号、同内容的本机草稿"})
        old=self.api.request(BASE)
        folder=Path(self.enterContext(TemporaryDirectory()))
        clone=folder/"clone.sqlite"
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as source, closing(sqlite3.connect(clone)) as target:
            source.backup(target)
        other=self.enterContext(running_httpd(clone))
        self.other_service=other
        other_api=AssistantAPI(other.server_port)
        new=other_api.request(BASE)
        self.assertNotEqual(old["memory_create_epoch"],new["memory_create_epoch"])
        self.assertEqual(old["drafts"],new["drafts"])
        self.assertEqual(new["drafts"],[row])
        self.poll()
        self.b.act("$('draftPanel').open=true")
        selector='#drafts li[data-draft-id="'+row["id"]+'"]'
        self.b.expect("document.querySelector("+json.dumps(selector)+")?.querySelector('button')?.textContent==='批准'","actual pending draft not presented")
        return row,old,new,other_api,selector

    @contextmanager
    def switched(self,new,*,hold=False,lose=False):
        entered,release=Event(),Event()
        replace=[False];posts=[];overviews=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="GET" and handler.path==BASE and replace[0] and status==200:
                    overviews.append(1)
                    body=new
                elif handler.command=="POST" and handler.path==BASE+"/drafts":
                    posts.append((status,body))
                    if hold:
                        entered.set()
                        if not release.wait(18):raise AssertionError("old committed reply not released")
                        if lose:status,body=503,{"error":"synthetic loss of old committed decision"}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:yield replace,posts,overviews,entered,release
            finally:release.set()

    def accept_old(self,selector):
        self.b.act("window.oldDraftButton=document.querySelector("+json.dumps(selector)+").querySelector('button');"
                   "window.oldDraftDecision=window.oldDraftButton.onclick;window.oldDraftButton.click()")

    def current_pending(self,row,new,selector):
        self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"])+"&&"
                      "state.drafts.find(r=>r.id==="+json.dumps(row["id"])+")?.state==='pending'&&"
                      "document.querySelector("+json.dumps(selector)+")?.querySelector('button')?.textContent==='批准'&&"
                      "!document.querySelector("+json.dumps(selector)+")?.querySelector('a[download]')",
                      "old decision was displayed as the replacement workspace's approval")

    def test_late_successful_old_decision_cannot_approve_replacement_draft(self):
        self.late(lose=False)

    def test_lost_old_decision_must_not_read_or_mutate_replacement_workspace(self):
        self.late(lose=True)

    def late(self,*,lose):
        row,old,new,other,selector=self.setup_pair()
        with self.switched(new,hold=True,lose=lose) as (replace,posts,overviews,entered,release):
            self.accept_old(selector)
            self.held(entered)
            # A's HTTP response is held AFTER its actual database commit.
            self.assertEqual(self.api.request(BASE)["drafts"][0]["state"],"approved")
            self.assertEqual(other.request(BASE)["drafts"][0]["state"],"pending")
            replace[0]=True
            self.poll()
            self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"replacement overview did not arrive")
            before=len(overviews)
            release.set()
            self.b.spin(.6)
            self.current_pending(row,new,selector)
            self.assertEqual(len(overviews),before,"old decision initiated a read in the replacement workspace")
            self.assertEqual(len(posts),1)
            self.assertEqual(other.request(BASE)["drafts"],[row])

    def test_observed_epoch_switch_retires_old_pending_button_without_post(self):
        row,old,new,other,selector=self.setup_pair()
        with self.switched(new) as (replace,posts,_,__,___):
            self.b.act("window.oldDraftButton=document.querySelector("+json.dumps(selector)+").querySelector('button');"
                       "window.oldDraftDecision=window.oldDraftButton.onclick;window.oldDraftButton.focus()")
            self.b.expect("document.activeElement===window.oldDraftButton","old actual button initially focused")
            replace[0]=True
            self.poll()
            self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"replacement overview did not arrive")
            self.b.act("window.oldDraftDecision()")
            self.b.spin(.5)
            self.assertEqual(posts,[],"old visible control retained approval authority in new epoch")
            self.current_pending(row,new,selector)
            self.b.expect("!window.oldDraftButton.isConnected","old pending decision node was not retired")
            self.b.expect("document.activeElement===$('draftPanel').querySelector('summary')",
                          "old focused decision was not safely retired")
        self.assertEqual(self.api.request(BASE)["drafts"],[row])
        self.assertEqual(other.request(BASE)["drafts"],[row])

    def test_new_overview_precedes_old_receipt_revision_and_still_replaces_old_scope(self):
        row,old,new,other,selector=self.setup_pair()
        waiting_post,release_post,waiting_get,release_get=[Event() for _ in range(4)]
        posts=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="POST" and handler.path==BASE+"/drafts":
                    posts.append(status);waiting_post.set()
                    if not release_post.wait(16):raise AssertionError("old decision not released")
                elif handler.command=="GET" and handler.path==BASE and status==200:
                    waiting_get.set()
                    if not release_get.wait(16):raise AssertionError("new overview not released")
                    body=new
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.accept_old(selector);self.held(waiting_post)
                self.b.act("window.pollFinished=false;window.testPoll().then(()=>window.pollFinished=true)")
                self.held(waiting_get)
                # The browser's refresh captured the old draftRevision. The
                # true old POST success now increments it before the distinct
                # replacement overview reaches the client.
                release_post.set()
                self.b.expect("state.memory_create_epoch==="+json.dumps(old["memory_create_epoch"])+"&&"
                              "state.drafts[0].state==='approved'&&document.querySelector('#drafts a[download]')",
                              "old receipt not applied to its own still-current workspace")
                release_get.set()
                self.b.expect("window.pollFinished===true","replacement overview did not settle")
                self.current_pending(row,new,selector)
            finally:
                release_post.set();release_get.set()
        self.assertEqual(posts,[200])
        self.assertEqual(other.request(BASE)["drafts"],[row])

    def unobserved_switch(self,*,approve):
        row,old,new,other,selector=self.setup_pair()
        posted=[]
        original=ServiceAPI.handle
        def switched(api,method,path,payload=None):
            # Simulate the new owner serving the same HTTP URL before the
            # browser sees its overview. The actual B API and B database,
            # not a fabricated response, handle the decision and validation.
            if api is self.srv.assistant and ((method=="POST" and path==BASE+"/drafts") or
                                               (method=="GET" and path==BASE)):
                if method=="POST":posted.append(dict(payload))
                return original(self.other_service.assistant,method,path,payload)
            return original(api,method,path,payload)
        def click_decision(value):
            title="批准" if value else "拒绝"
            self.b.act("[...document.querySelector("+json.dumps(selector)+").querySelectorAll('button')].find(b=>b.textContent==="+json.dumps(title)+").click()")
        with patch.object(ServiceAPI,"handle",switched):
            self.b.expect("state.memory_create_epoch==="+json.dumps(old["memory_create_epoch"]),"old preview epoch not retained before first click")
            click_decision(approve)
            self.b.spin(.6)
            self.assertEqual(other.request(BASE)["drafts"],[row],"old unobserved workspace decision reached actual new SQLite")
            self.b.expect("document.querySelector("+json.dumps(selector)+")?.querySelector('button')?.textContent==='核对草稿状态'&&"
                          "$('notice').textContent.includes('本机服务已变化')",
                          "stale admission must explain the changed workspace without offering automatic replay")
            self.assertEqual(posted,[{"id":row["id"],"approve":approve,"epoch":old["memory_create_epoch"]}])
            self.poll()
            self.current_pending(row,new,selector)
            click_decision(not approve)
            terminal="rejected" if approve else "approved"
            self.b.expect("state.drafts[0].state==="+json.dumps(terminal),"fresh explicit decision on actual new workspace failed")
            self.assertEqual(posted,[{"id":row["id"],"approve":approve,"epoch":old["memory_create_epoch"]},
                                     {"id":row["id"],"approve":not approve,"epoch":new["memory_create_epoch"]}])
            receipt=other.request(BASE)["drafts"][0]
            self.assertEqual(receipt,{**row,"state":terminal})
            with self.assertRaises(ClientError):
                other.request(BASE+"/drafts",{"id":row["id"],"approve":approve,"epoch":new["memory_create_epoch"]})
            self.assertEqual(other.request(BASE)["drafts"],[receipt])
        self.assertEqual(self.api.request(BASE)["drafts"],[row])
        # Existing trusted local callers still use the exact legacy contract.
        terminal=self.api.request(BASE+"/drafts",{"id":row["id"],"approve":approve})
        self.assertEqual(terminal["state"],"approved" if approve else "rejected")

    def test_unobserved_replacement_rejects_old_approval_before_new_database_admission(self):
        self.unobserved_switch(approve=True)

    def test_unobserved_replacement_rejects_old_rejection_before_new_database_admission(self):
        self.unobserved_switch(approve=False)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="DraftDecisionEpoch",verbosity=2)
