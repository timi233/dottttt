"""Ordinary Web memory edit/delete scoped to the reviewed local workspace.

Actual private WebKit, two independent disposable SQLite services and HTTP.
The fixture switches the same-origin admission/snapshot to the other actual
service; no user's data, native client, model, or external endpoint.
"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI as ServiceAPI
from assistant_desktop import AssistantAPI, BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_task_alerts import running_httpd

PATH=BASE+"/memory"
OLD="仅合成原有记忆"
EDIT="仅合成更新后的记忆"
DRAFT="  另一份尚未保存的独立记忆草稿  "


class MemoryMutationEpoch(TestCase):
    setUp=DashboardPollWebKit.setUp
    held=DashboardPollWebKit.held
    poll=InlineEvidenceRefresh.poll

    def setup_pair(self):
        row=self.api.request(PATH,{"text":OLD})
        old=self.api.request(BASE)
        folder=Path(self.enterContext(TemporaryDirectory()))
        clone=folder/"clone.sqlite"
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as source, closing(sqlite3.connect(clone)) as other:
            source.backup(other)
        other_service=self.enterContext(running_httpd(clone))
        replacement=AssistantAPI(other_service.server_port)
        new=replacement.request(BASE)
        self.assertNotEqual(old["memory_create_epoch"],new["memory_create_epoch"])
        self.assertEqual(old["memory"],new["memory"])
        self.assertEqual(new["memory"],[row])
        self.poll()
        self.b.act("$('memPanel').open=true;window.questions=0;"
                   "window.prompt=()=>{window.questions++;return "+json.dumps(EDIT)+"};"
                   "window.confirm=()=>{window.questions++;return true};"
                   "$('memText').value="+json.dumps(DRAFT)+";$('memText').dispatchEvent(new Event('input',{bubbles:true}))")
        selector='#memory li[data-memory-id="'+row["id"]+'"]'
        self.b.expect("Array.from(document.querySelector("+json.dumps(selector)+")?.querySelectorAll('button')||[],"
                      "b=>b.textContent).join('|')==='编辑记忆|删除记忆|多行编辑'",
                      "exact reviewed memory card not rendered")
        return row,old,new,other_service,replacement,selector

    def click(self,selector,*,remove):
        label="删除记忆" if remove else "编辑记忆"
        self.b.act("[...document.querySelector("+json.dumps(selector)+").querySelectorAll('button')]"
                   ".find(b=>b.textContent==="+json.dumps(label)+").click()")

    def expected(self,row,epoch,*,remove):
        return {"id":row["id"],"if_match":sha256((row["id"]+"\0"+row["text"]).encode()).hexdigest(),
                "epoch":epoch,**({"delete":True} if remove else {"text":EDIT})}

    def unobserved(self,*,remove):
        row,old,new,other_service,replacement,selector=self.setup_pair()
        posted=[]
        original=ServiceAPI.handle
        def switched(api,method,path,payload=None):
            if api is self.srv.assistant and ((method=="POST" and path==PATH) or (method=="GET" and path==BASE)):
                if method=="POST":posted.append(dict(payload))
                return original(other_service.assistant,method,path,payload)
            return original(api,method,path,payload)
        with patch.object(ServiceAPI,"handle",switched):
            self.b.expect("state.memory_create_epoch==="+json.dumps(old["memory_create_epoch"]),"old review epoch not loaded")
            self.click(selector,remove=remove)
            self.b.spin(.7)
            self.assertEqual(replacement.request(BASE)["memory"],[row],"old unobserved workspace edit/delete actually changed replacement SQLite")
            self.assertEqual(posted,[self.expected(row,old["memory_create_epoch"],remove=remove)])
            self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"])+"&&"
                          "document.querySelector("+json.dumps(selector)+")?.textContent.includes("+json.dumps(OLD)+")",
                          "stale scope rejection didn't recover replacement overview")
            self.click(selector,remove=not remove)
            expected=[{**row,"text":EDIT}] if remove else []
            condition="state.memory.length===1&&state.memory[0].text==="+json.dumps(EDIT) if remove else "state.memory.length===0"
            self.b.expect(condition+"&&$('memText').value==="+json.dumps(DRAFT),
                          "fresh independent edit/delete failed or erased another draft")
            self.assertEqual(posted,[self.expected(row,old["memory_create_epoch"],remove=remove),
                                     self.expected(row,new["memory_create_epoch"],remove=not remove)])
            self.assertEqual(replacement.request(BASE)["memory"],expected)
        self.assertEqual(self.api.request(BASE)["memory"],[row])

    def test_unobserved_replacement_refuses_old_edit(self):
        self.unobserved(remove=False)

    def test_unobserved_replacement_refuses_old_delete(self):
        self.unobserved(remove=True)

    def late(self,*,remove):
        row,old,new,other_service,replacement,selector=self.setup_pair()
        entered,release=Event(),Event()
        switching=[False];posts=[];overviews=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="POST" and handler.path==PATH:
                    posts.append(status);entered.set()
                    if not release.wait(16):raise AssertionError("old receipt was not released")
                elif handler.command=="GET" and handler.path==BASE and switching[0] and status==200:
                    overviews.append(1);body=new
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.click(selector,remove=remove)
                self.held(entered)
                self.assertEqual(self.api.request(BASE)["memory"],[] if remove else [{**row,"text":EDIT}])
                self.assertEqual(replacement.request(BASE)["memory"],[row])
                switching[0]=True;self.poll()
                self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"new workspace overview missing")
                observed=len(overviews)
                release.set();self.b.spin(.5)
                self.b.expect("state.memory.length===1&&state.memory[0].text==="+json.dumps(OLD)+"&&"
                              "$('memText').value==="+json.dumps(DRAFT)+"&&$('notice').textContent.includes('当前工作区已变化')",
                              "a late old memory receipt did not identify and preserve the new workspace")
                self.assertEqual(len(overviews),observed,"late old receipt triggered a new-scope overview read")
                self.assertEqual(posts,[200])
                self.assertEqual(replacement.request(BASE)["memory"],[row])
            finally:release.set()

    def test_late_old_edit_receipt_preserves_current_workspace_and_draft(self):
        self.late(remove=False)

    def test_late_old_delete_receipt_preserves_current_workspace_and_draft(self):
        self.late(remove=True)

    def test_independent_replacement_decision_while_old_receipt_is_held_keeps_newer_receipt(self):
        row,old,new,other_service,replacement,selector=self.setup_pair()
        entered,release=Event(),Event()
        switching=[False];posted=[];responses=[];reads=[]
        handle,reply=ServiceAPI.handle,Handler.reply
        def dispatch(api,method,path,payload=None):
            if api is self.srv.assistant and ((method=="POST" and path==PATH) or (method=="GET" and path==BASE)):
                if method=="POST":posted.append(dict(payload))
                if switching[0]:
                    if method=="GET":reads.append(path)
                    return handle(other_service.assistant,method,path,payload)
            return handle(api,method,path,payload)
        def responses_at_edge(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent","") and handler.command=="POST" and handler.path==PATH:
                responses.append(status)
                if len(responses)==1:
                    entered.set()
                    if not release.wait(16):raise AssertionError("old receipt was not released")
            return reply(handler,status,body,html)
        with patch.object(ServiceAPI,"handle",dispatch),patch.object(Handler,"reply",responses_at_edge):
            try:
                self.click(selector,remove=False);self.held(entered)
                switching[0]=True;self.poll()
                self.b.expect("state.memory_create_epoch==="+json.dumps(new["memory_create_epoch"]),"new workspace not shown")
                self.click(selector,remove=True)
                self.b.expect("state.memory.length===0&&$('notice').textContent==='记忆已删除。'",
                              "old pending operation blocked the new workspace's independent explicit decision")
                self.assertEqual(replacement.request(BASE)["memory"],[])
                self.b.spin(.3)
                observed=len(reads)
                release.set();self.b.spin(.5)
                self.b.expect("state.memory.length===0&&$('notice').textContent==='记忆已删除。'&&"
                              "$('memText').value==="+json.dumps(DRAFT),
                              "old receipt overtook the newer independent current decision")
                self.assertEqual(len(reads),observed)
                self.assertEqual(responses,[200,200])
                self.assertEqual(posted,[self.expected(row,old["memory_create_epoch"],remove=False),
                                         self.expected(row,new["memory_create_epoch"],remove=True)])
            finally:release.set()
        self.assertEqual(self.api.request(BASE)["memory"],[{**row,"text":EDIT}])


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="MemoryMutationEpoch",verbosity=2)
