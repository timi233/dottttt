"""Actual ordinary Workbench -> chat task handoff, local/loopback only."""
import json
import socket
from threading import Event, local
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler, Workbench
from test_task_alerts import TaskAlertsTests


class TaskLinkReceipt(DashboardPollWebKit):
    def setup_handoff(self):
        a,b=[self.api.request(BASE+"/threads",{"title":title})["id"]
             for title in ("合成原会话甲","合成另一会话乙")]
        fixture=TaskAlertsTests();port=self.srv.server_port
        task=fixture.new_task(port,label="合成待关联附件")
        fixture.upload(port,task);fixture.outcome(port,task,"complete")
        self.b.navigate(f"http://127.0.0.1:{port}/#task={task}")
        self.b.expect("document.querySelector('#state').textContent==='已完成'&&"
                      f"document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task}'",
                      "real completed task entry missing")
        self.b.act("document.querySelector('#attachToChat').click()")
        self.b.expect("!document.querySelector('#taskAttachTray').hidden&&"
                      "document.querySelector('#taskAttachPreview').textContent==='待关联：合成待关联附件'",
                      "actual task handoff preview missing")
        self.select_thread(a,"合成原会话甲")
        self.b.expect("!document.querySelector('#taskAttachConfirm').disabled&&"
                      "document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')", "original exact link not ready")
        return a,b,task

    def select_thread(self,thread,label):
        self.b.act(f"Array.from(document.querySelectorAll('#threads button')).find(b=>b.dataset.threadId==={json.dumps(thread)}).click()")
        self.b.expect(f"active==={json.dumps(thread)}&&document.querySelector('#chatTitle').textContent==={json.dumps(label)}", "actual thread not selected")

    def new_draft(self):
        self.b.act("{const p=document.querySelector('#prompt');p.value='乙的尚未发送新内容';p.dispatchEvent(new Event('input',{bubbles:true}));p.focus()}")
        self.b.expect("document.activeElement.id==='prompt'&&document.querySelector('#prompt').value==='乙的尚未发送新内容'", "B draft/focus not available")

    def current_b(self,b):
        self.b.expect(f"active==={json.dumps(b)}&&document.activeElement.id==='prompt'&&"
                      "document.querySelector('#prompt').value==='乙的尚未发送新内容'&&"
                      "document.querySelector('#linkedTaskTray').hidden", "late handoff changed unrelated B or its draft/focus")

    def test_precommit_lost_a_cannot_retarget_to_b_and_only_exact_original_read(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench
        original_post,original_get,original_handler,original_reply=(Workbench.link_chat_task,Workbench.chat_task_links,
                                                                    Handler.do_POST,Handler.reply)
        writes=[];reads=[];socket_owner=local();entered,release,committed,other_bound=Event(),Event(),Event(),Event()
        wrong_read=False;hold_exact=False;read_held,read_release=Event(),Event()
        def dispatch(handler):
            socket_owner.handler=handler
            try:return original_handler(handler)
            finally:socket_owner.handler=None
        def link(owner,thread,payload):
            if owner is wb:
                writes.append((thread,dict(payload)))
                if thread==a and len(writes)==1:
                    # The actual handler has already parsed the full POST.
                    # Lose the connection BEFORE its real SQLite link; it can
                    # still commit after the user switches conversation.
                    handler=socket_owner.handler
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;entered.set()
                    if not release.wait(30):raise AssertionError("original link not released")
                    result=original_post(owner,thread,payload);committed.set();return result
                result=original_post(owner,thread,payload)
                if thread==b:other_bound.set()
                return result
            return original_post(owner,thread,payload)
        def links(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path==BASE+"/threads/"+a+"/task-links" and status==200:
                if wrong_read:return original_reply(handler,200,original_get(wb,b),html)
                if hold_exact:
                    read_held.set()
                    if not read_release.wait(20):raise AssertionError("original read not released")
            return original_reply(handler,status,body,html)
        with patch.object(Handler,"do_POST",dispatch),patch.object(Workbench,"link_chat_task",link),\
             patch.object(Workbench,"chat_task_links",links),patch.object(Handler,"reply",reply):
            try:
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(entered)
                self.select_thread(b,"合成另一会话乙");self.new_draft()
                self.b.expect("!attachBusy&&!document.querySelector('#taskAttachTray').hidden", "lost original link left indefinite busy")
                self.assertEqual(original_get(wb,a)["tasks"],[])
                self.assertEqual(original_get(wb,b)["tasks"],[])
                # Baseline re-arms the same confirm button for B. If it is
                # offered, exercise that real user choice while A is still
                # blocked; old product actually links the task to B first.
                self.b.act("{const button=document.querySelector('#taskAttachConfirm');"
                           "if(!button.disabled&&button.textContent==='确认关联当前会话')button.click();}")
                self.b.spin(.3)
                if len(writes)>1:
                    self.held(other_bound)
                    self.assertEqual([r['task_id'] for r in original_get(wb,b)["tasks"]],[task])
                    print("ACTUAL_BASELINE_RETARGET original_a_pending=1 b_post=1 b_durable_link=1",flush=True)
                self.assertEqual(writes,[(a,{"task_id":task})],"unconfirmed original handoff exposed a second binding POST")
                self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                              "document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('关联未确认')&&"
                              "document.querySelector('#taskAttachCancel').disabled","unknown original not held read-only")
                self.current_b(b)
                before=reads.count(a)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('仍未核实')&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                              "!document.querySelector('#taskAttachConfirm').disabled","absence while old POST pending unlocked retarget")
                self.assertEqual(reads.count(a),before+1);self.assertEqual(len(writes),1)
                release.set();self.held(committed)
                self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task])
                wrong_read=True
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('仍未核实')&&"
                              "!document.querySelector('#taskAttachConfirm').disabled","wrong/empty original read incorrectly confirmed task")
                self.assertEqual(reads.count(a),before+2);self.assertEqual(len(writes),1)
                wrong_read=False;hold_exact=True
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(read_held);self.new_draft();read_release.set()
                self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#notice').textContent.includes('已核对')&&"
                              "document.querySelector('#notice').textContent.includes('合成原会话甲')", "matching original read failed visible confirmation")
                self.current_b(b)
                self.assertEqual(reads.count(a),before+3)
                self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(original_get(wb,b)["tasks"],[])
                self.select_thread(a,"合成原会话甲")
                self.b.expect(f"document.querySelector('#linkedTaskList a')?.getAttribute('href')==='/#task={task}'","actual original chat link missing")
                self.select_thread(b,"合成另一会话乙");self.current_b(b)
                print("ACTUAL_WEBKIT_TASK_HANDOFF original_post=1 b_post=0 absent_read=1 wrong_read=1 exact_read=1 stored_original_link=1 next_draft_focus=1",flush=True)
            finally:release.set();read_release.set()


    def test_genuine_post_receipt_releases_exact_href_before_list_and_preserves_link_focus(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench
        original_link,original_get,original_reply=Workbench.link_chat_task,Workbench.chat_task_links,Handler.reply
        fixture=TaskAlertsTests();port=self.srv.server_port
        sibling=fixture.new_task(port,label="另一条已关联合成附件")
        fixture.upload(port,sibling);fixture.outcome(port,sibling,"complete")
        original_link(wb,a,{"task_id":sibling});self.b.act("loadLinkedTasks(active)")
        self.b.expect(f"!!document.querySelector('#linkedTaskList a[href=\"/#task={sibling}\"]')", "existing unrelated task not visible")
        writes=[];post_receipt=[];list_held,release_list=Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_link(owner,thread,payload)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.path==BASE+"/threads/"+a+"/task-links":
                if handler.command=="POST" and status==200:post_receipt.append(body)
                if handler.command=="GET" and status==200 and post_receipt and not list_held.is_set():
                    list_held.set()
                    if not release_list.wait(20):raise AssertionError("subsequent actual list not released")
            return original_reply(handler,status,body,html)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Handler,"reply",hold):
            try:
                target=f"Array.from(document.querySelectorAll('#linkedTaskList a')).find(a=>a.getAttribute('href')==='/#task={task}')"
                other=f"Array.from(document.querySelectorAll('#linkedTaskList a')).find(a=>a.getAttribute('href')==='/#task={sibling}')"
                self.b.expect(f"!{target}&&!!{other}", "new task appeared linked before user confirmation")
                self.b.act(f"""{{window.linkShown=null;const start=performance.now();
                  new MutationObserver(()=>{{if(window.linkShown===null&&{target})window.linkShown=performance.now()-start;}})
                  .observe(document.querySelector('#linkedTaskList'),{{childList:true,subtree:true}});
                  document.querySelector('#taskAttachConfirm').click();}}""")
                self.held(list_held)
                self.b.expect(f"!!{target}&&!!{other}&&window.linkShown!==null&&window.linkShown<=5000&&"
                              f"{target}.closest('li').textContent.includes('任务状态待刷新')&&"
                              f"!{target}.closest('li').textContent.includes('已完成')&&"
                              "document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#notice').textContent.includes('合成原会话甲')", "verified link depended on unrelated list or invented task status")
                self.assertEqual(post_receipt,[{"task_id":task}]);self.assertEqual(writes,[(a,{"task_id":task})])
                self.assertEqual([r["task_id"] for r in original_get(wb,a)["tasks"]],[task,sibling])
                self.b.act(f"{target}.focus()")
                self.b.expect(f"document.activeElement.getAttribute('href')==='/#task={task}'", "exact verified link not focused")
                release_list.set()
                self.b.expect(f"document.activeElement.getAttribute('href')==='/#task={task}'&&"
                              f"!!{other}&&{target}.closest('li').textContent.includes('已完成')&&"
                              f"!{target}.closest('li').textContent.includes('任务状态待刷新')", "actual list displaced focus or failed to replace provisional status")
                self.assertEqual(original_get(wb,b)["tasks"],[]);self.assertEqual(len(writes),1)
                self.b.act("document.title='task-link-ms:'+Math.round(window.linkShown)")
                deadline=monotonic()+2;title=b""
                while monotonic()<deadline and not title.startswith(b"task-link-ms:"):
                    self.b.spin(.025);title=self.b._title(self.b.view) or b""
                self.assertTrue(title.startswith(b"task-link-ms:"),"browser exact href timing witness missing")
                elapsed=int(title.split(b":",1)[1])
                print(f"ACTUAL_WEBKIT_TASK_LINK_REAL_ACK href_before_list=1 browser_ms={elapsed} no_invented_status=1 exact_focus=1 one_post=1 sibling_preserved=1",flush=True)
            finally:release_list.set()

    def test_real_deadline_precommit_keeps_original_a_while_b_active(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench
        original_post,original_get=Workbench.link_chat_task,Workbench.chat_task_links
        writes=[];reads=[];entered,release,committed=Event(),Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:
                writes.append((thread,dict(payload)))
                if thread==a:
                    entered.set()
                    if not release.wait(30):raise AssertionError("old association not released")
                    value=original_post(owner,thread,payload);committed.set();return value
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        self.b.act(f"""{{const real=window.fetch.bind(window);window.taskAttachTimer={{rejected:false,aborted:false,elapsed:null}};
         window.fetch=(path,opts)=>{{if(path!={json.dumps(BASE+'/threads/'+a+'/task-links')}||opts?.method!=='POST')return real(path,opts);
           const start=performance.now();return real(path,opts).catch(error=>{{
             window.taskAttachTimer.rejected=true;window.taskAttachTimer.aborted=opts?.signal?.aborted===true;
             window.taskAttachTimer.elapsed=performance.now()-start;throw error;}});}};}}""")
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read):
            try:
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(entered);self.select_thread(b,"合成另一会话乙");self.new_draft()
                self.b.expect("document.querySelector('#taskAttachConfirm').disabled&&"
                              "document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')", "inflight original association retargeted")
                self.b.spin(11)
                self.b.expect("window.taskAttachTimer.rejected&&window.taskAttachTimer.aborted&&window.taskAttachTimer.elapsed>=11900&&"
                              "!document.querySelector('#taskAttachConfirm').disabled&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('关联未确认')&&"
                              "document.querySelector('#taskAttachCancel').disabled", "real deadline did not expose only exact original read")
                self.current_b(b);self.assertEqual(original_get(wb,a)["tasks"],[]);self.assertEqual(original_get(wb,b)["tasks"],[])
                count=reads.count(a)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('仍未核实')&&"
                              "!document.querySelector('#taskAttachConfirm').disabled", "still pending original read released retry")
                self.assertEqual(reads.count(a),count+1);self.assertEqual(writes,[(a,{"task_id":task})])
                release.set();self.held(committed)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#notice').textContent.includes('已核对')&&"
                              "document.querySelector('#notice').textContent.includes('合成原会话甲')", "actual committed original failed exact read")
                self.current_b(b)
                self.assertEqual(reads.count(a),count+2);self.assertEqual(writes,[(a,{"task_id":task})])
                self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task]);self.assertEqual(original_get(wb,b)["tasks"],[])
                print("ACTUAL_WEBKIT_TASK_LINK_DEADLINE actual_abort_ge_11900=1 original_post=1 b_post=0 explicit_original_reads=2",flush=True)
            finally:release.set()

    def test_genuine_late_a_receipt_does_not_navigate_b_or_clear_b_draft(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench
        original_link,original_get,original_reply=Workbench.link_chat_task,Workbench.chat_task_links,Handler.reply
        writes=[];committed,release=Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_link(owner,thread,payload)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==BASE+"/threads/"+a+"/task-links" and status==200:
                committed.set()
                if not release.wait(20):raise AssertionError("valid task link receipt not released")
            return original_reply(handler,status,body,html)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Handler,"reply",hold):
            try:
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(committed);self.select_thread(b,"合成另一会话乙");self.new_draft()
                self.b.expect("document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')&&"
                              "document.querySelector('#taskAttachConfirm').disabled", "valid pending receipt retargeted to B")
                release.set()
                self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#notice').textContent.includes('合成原会话甲')&&"
                              "document.querySelector('#notice').textContent.includes('当前会话未改变')", "late valid A receipt silently lost or navigated")
                self.current_b(b)
                self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(original_get(wb,b)["tasks"],[])
                self.select_thread(a,"合成原会话甲")
                self.b.expect(f"document.querySelector('#linkedTaskList a')?.getAttribute('href')==='/#task={task}'","actual A association missing")
                print("ACTUAL_WEBKIT_TASK_LINK_LATE_ACK one_post=1 original_a_visible_notice=1 b_focus_draft_preserved=1",flush=True)
            finally:release.set()


    def test_service_epoch_change_prevents_old_a_receipt_or_later_read_from_confirming(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench
        original_link,original_get,original_reply=Workbench.link_chat_task,Workbench.chat_task_links,Handler.reply
        writes=[];reads=[];committed,release=Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_link(owner,thread,payload)
        def get(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==BASE+"/threads/"+a+"/task-links" and status==200:
                committed.set()
                if not release.wait(20):raise AssertionError("old service receipt not released")
            return original_reply(handler,status,body,html)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",get),patch.object(Handler,"reply",hold):
            try:
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(committed);self.select_thread(b,"合成另一会话乙");self.new_draft()
                old=self.srv.assistant;old_epoch=old._memory_create_epoch
                self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
                epoch=self.api.request(BASE)["memory_create_epoch"];self.assertNotEqual(epoch,old_epoch)
                self.b.act("window.testPoll()")
                self.b.expect(f"state.memory_create_epoch==={json.dumps(epoch)}&&"
                              "document.querySelector('#taskAttachThread').textContent.includes('本机服务已经变化')", "new actual server epoch not observed")
                before=reads.count(a);release.set()
                self.b.expect("!document.querySelector('#taskAttachConfirm').disabled&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('关联未确认')&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'", "old receipt confirmed across service epoch")
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('无法确认原工作区')&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('未发出请求')&&"
                              "!document.querySelector('#taskAttachTray').hidden", "changed service falsely confirmed original link")
                self.current_b(b);self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(reads.count(a),before)
                self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task]);self.assertEqual(original_get(wb,b)["tasks"],[])
                print("ACTUAL_WEBKIT_TASK_LINK_EPOCH old_receipt_unconfirmed=1 no_cross_epoch_read=1 one_post=1 current_b_preserved=1",flush=True)
            finally:release.set()


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(TaskLinkReceipt(name) for name in (
        "test_precommit_lost_a_cannot_retarget_to_b_and_only_exact_original_read",
        "test_genuine_post_receipt_releases_exact_href_before_list_and_preserves_link_focus",
        "test_real_deadline_precommit_keeps_original_a_while_b_active",
        "test_genuine_late_a_receipt_does_not_navigate_b_or_clear_b_draft",
        "test_service_epoch_change_prevents_old_a_receipt_or_later_read_from_confirming"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
