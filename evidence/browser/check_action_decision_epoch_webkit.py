"""Ordinary reviewed file actions with a changed local workspace.

Two actual disposable SQLite services, separate owned artifact roots, private
WebKit. Only the browser's same-origin overview is replaced by the other
service's genuine snapshot. A synthetic confirmation accepts the explicitly
clicked preview; no user files, model, or external endpoint.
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


class ActionDecisionEpoch(TestCase):
    setUp=DashboardPollWebKit.setUp
    held=DashboardPollWebKit.held
    poll=InlineEvidenceRefresh.poll

    def setup_pair(self):
        row=self.api.request(BASE+"/actions",{"title":"合成文件审批","text":"# 只属于试验的合成 Markdown"})
        old=self.api.request(BASE)
        target=Path(row["destination"])
        self.assertFalse(target.exists())
        folder=Path(self.enterContext(TemporaryDirectory()))
        clone=folder/"clone.sqlite"
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as source, closing(sqlite3.connect(clone)) as saved:
            source.backup(saved)
        other_service=self.enterContext(running_httpd(clone))
        other=AssistantAPI(other_service.server_port)
        new=other.request(BASE)
        self.assertNotEqual(old["memory_create_epoch"],new["memory_create_epoch"])
        self.assertEqual(old["actions"],new["actions"])
        self.assertEqual(new["actions"],[row])
        self.assertNotEqual(other_service.assistant.actions.root,target.parent)
        self.assertFalse(other_service.assistant.actions.root.exists())
        self.poll()
        self.b.act("$('actionPanel').open=true;"
                   "window.confirmations=0;window.confirm=()=>{window.confirmations++;return true}")
        selector='#actions li[data-action-id="'+row["id"]+'"]'
        self.b.expect("document.querySelector("+json.dumps(selector)+")?.querySelector('button')?.textContent==='批准并写入'",
                      "the exact pending action preview did not load")
        return row,old,new,other,other_service,selector

    def old_button(self,selector,*,approve=True):
        label="批准并写入" if approve else "拒绝写入"
        self.b.act("window.oldActionButton=[...document.querySelector("+json.dumps(selector)+").querySelectorAll('button')]"
                   ".find(b=>b.textContent==="+json.dumps(label)+");window.oldActionDecision=oldActionButton.onclick;oldActionButton.focus()")
        self.b.expect("document.activeElement===oldActionButton","actual reviewed action button was not focused")

    @contextmanager
    def switched(self,new,*,hold=False,lose=False):
        replacement=[False]
        entered,release=Event(),Event()
        posts,overviews=[],[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="GET" and handler.path==BASE and status==200 and replacement[0]:
                    overviews.append(1);body=new
                elif handler.command=="POST" and handler.path==BASE+"/actions":
                    posts.append((status,body));entered.set()
                    if hold:
                        if not release.wait(16):raise AssertionError("old committed action response not released")
                        if lose:status,body=503,{"error":"synthetic lost action decision"}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:yield replacement,posts,overviews,entered,release
            finally:release.set()

    def expect_pending(self,row,new,selector):
        self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"])+"&&"
                      "state.actions.find(r=>r.id==="+json.dumps(row["id"])+")?.state==='pending'&&"
                      "document.querySelector("+json.dumps(selector)+")?.querySelector('.action-state')?.textContent==='待核对'&&"
                      "document.querySelector("+json.dumps(selector)+")?.querySelectorAll('button').length===2",
                      "stale terminal file-action receipt was presented as current workspace state")

    def late(self,*,approve,lose):
        row,old,new,other,other_service,selector=self.setup_pair()
        with self.switched(new,hold=True,lose=lose) as (replacement,posts,overviews,entered,release):
            self.old_button(selector,approve=approve)
            self.b.act("oldActionButton.click()");self.held(entered)
            receipt=self.api.request(BASE)["actions"][0]
            self.assertEqual(receipt["state"],"written" if approve else "rejected")
            self.assertEqual(other.request(BASE)["actions"],[row])
            target=Path(row["destination"])
            if approve:self.assertEqual(target.read_text(),row["text"])
            else:self.assertFalse(target.exists())
            replacement[0]=True;self.poll()
            self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"new workspace overview missing")
            observed=len(overviews)
            release.set();self.b.spin(.5)
            self.expect_pending(row,new,selector)
            self.assertEqual(len(overviews),observed,"stale decision triggered a read in the replacement workspace")
            self.assertEqual(len(posts),1)
            self.assertEqual(other.request(BASE)["actions"],[row])
            self.assertFalse(other_service.assistant.actions.root.exists())
            self.assertEqual(target.exists(),approve)

    def test_old_real_written_receipt_never_becomes_new_workspace_file_success(self):
        self.late(approve=True,lose=False)

    def test_lost_old_rejection_never_checks_new_scope(self):
        self.late(approve=False,lose=True)

    def test_old_visible_control_retires_before_confirm_and_post(self):
        row,old,new,other,other_service,selector=self.setup_pair()
        with self.switched(new) as (replacement,posts,_,__,___):
            self.old_button(selector)
            replacement[0]=True;self.poll()
            self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"new workspace overview missing")
            self.b.act("oldActionDecision()");self.b.spin(.5)
            self.assertEqual(posts,[],"retired old file-action control triggered an actual decision")
            self.b.expect("window.confirmations===0&&!oldActionButton.isConnected&&"
                          "document.activeElement===$('actionPanel').querySelector('summary')",
                          "retired approval control retained confirmation or focus")
            self.expect_pending(row,new,selector)
        self.assertEqual(self.api.request(BASE)["actions"],[row])
        self.assertEqual(other.request(BASE)["actions"],[row])
        self.assertFalse(Path(row["destination"]).exists())
        self.assertFalse(other_service.assistant.actions.root.exists())

    def test_unobserved_switch_submits_captured_epoch_and_fresh_new_preview_still_works(self):
        row,old,new,other,other_service,selector=self.setup_pair()
        fresh=other.request(BASE+"/actions",{"title":"新工作区合成预览","text":"# 仅新测试工作区"})
        old_epoch,new_epoch=old["memory_create_epoch"],new["memory_create_epoch"]
        posted=[]
        original=ServiceAPI.handle
        def switched(api,method,path,payload=None):
            if api is self.srv.assistant and ((method=="POST" and path==BASE+"/actions") or
                                               (method=="GET" and path==BASE)):
                if method=="POST":posted.append(dict(payload))
                return original(other_service.assistant,method,path,payload)
            return original(api,method,path,payload)
        with patch.object(ServiceAPI,"handle",switched):
            self.old_button(selector)
            self.b.act("oldActionButton.click()")
            self.b.expect("$('notice').textContent.includes('本机服务已变化')&&"
                          "document.querySelector("+json.dumps(selector)+")?.querySelector('button')?.textContent==='核对本机记录'",
                          "a different actual service must reject stale scope before any file write")
            self.assertEqual(posted,[{"id":row["id"],"binding":row["binding"],"approve":True,"epoch":old_epoch}])
            self.assertEqual(other.request(BASE)["actions"],[fresh,row])
            self.assertFalse(Path(row["destination"]).exists())
            self.assertFalse(Path(fresh["destination"]).exists())
            self.poll()
            self.expect_pending(row,new,selector)
            fresh_selector='#actions li[data-action-id="'+fresh["id"]+'"]'
            self.b.act("document.querySelector("+json.dumps(fresh_selector)+")?.querySelector('button').click()")
            self.b.expect("document.querySelector("+json.dumps(fresh_selector)+")?.querySelector('.action-state').textContent==='已写入'",
                          "the independently reviewed new-workspace preview was not executable")
            self.assertEqual(posted,[{"id":row["id"],"binding":row["binding"],"approve":True,"epoch":old_epoch},
                                     {"id":fresh["id"],"binding":fresh["binding"],"approve":True,"epoch":new_epoch}])
            latest=other.request(BASE)["actions"]
            self.assertEqual(latest[0]["state"],"written")
            self.assertEqual(latest[1],row)
            target=Path(fresh["destination"])
            self.assertEqual(target.read_bytes(),fresh["text"].encode())
            with self.assertRaises(ClientError):
                other.request(BASE+"/actions",{"id":fresh["id"],"binding":fresh["binding"],"approve":False,"epoch":new_epoch})
            self.assertEqual(other.request(BASE)["actions"],latest)
            self.assertEqual(target.read_bytes(),fresh["text"].encode())
        self.assertEqual(self.api.request(BASE)["actions"],[row])
        self.assertFalse(Path(row["destination"]).exists())


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ActionDecisionEpoch",verbosity=2)
