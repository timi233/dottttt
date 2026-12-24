"""Actual ordinary Workbench -> chat task handoff, local/loopback only."""
from ctypes import CDLL, c_char_p, c_int, c_uint, c_ulong, c_void_p
from hashlib import sha256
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
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler, Workbench
from test_task_alerts import TaskAlertsTests


TASK_LINK_KEY="dottttt.task-link.v1"
TASK_LINK_KIND="task-link"


def press_return(view):
    # Real authenticated private X11 keyboard activation, no synthetic DOM
    # key event or external/user display. The runner proves this namespace.
    gtk,gdk=CDLL("libgtk-3.so.0"),CDLL("libgdk-3.so.0")
    x,xt=CDLL("libX11.so.6"),CDLL("libXtst.so.6")
    conn=bind(x,"XOpenDisplay",c_void_p,c_char_p)(None)
    if not conn:raise RuntimeError("cannot use isolated keyboard display")
    try:
        window=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(view)
        surface=bind(gtk,"gtk_widget_get_window",c_void_p,c_void_p)(window)
        xid=bind(gdk,"gdk_x11_window_get_xid",c_ulong,c_void_p)(surface)
        bind(x,"XSetInputFocus",c_int,c_void_p,c_ulong,c_int,c_ulong)(conn,xid,2,0)
        bind(gtk,"gtk_widget_grab_focus",None,c_void_p)(view)
        symbol=bind(x,"XKeysymToKeycode",c_uint,c_void_p,c_ulong)(conn,0xff0d)
        press=bind(xt,"XTestFakeKeyEvent",c_int,c_void_p,c_uint,c_int,c_ulong)
        if not press(conn,symbol,1,0) or not press(conn,symbol,0,0):raise RuntimeError("private Enter failed")
        bind(x,"XSync",c_int,c_void_p,c_int)(conn,0)
    finally:bind(x,"XCloseDisplay",c_int,c_void_p)(conn)


class TaskLinkReceipt(DashboardPollWebKit):
    def link_pointer(self,task,thread,epoch):
        detail=self.srv.workbench.status(task)
        digest=sha256(json.dumps([TASK_LINK_KIND,epoch,task,thread,detail["instruction"],detail["expected"],detail.get("source")],
                                 ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        raw=f"sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})"
        self.b.expect(f"!!{raw}&&JSON.parse({raw}).length===1&&"
                      f"Object.keys(JSON.parse({raw})[0]).sort().join(',')==='digest,epoch,kind,task,thread'&&"
                      f"JSON.parse({raw})[0].kind==={json.dumps(TASK_LINK_KIND)}&&"
                      f"JSON.parse({raw})[0].task==={json.dumps(task)}&&JSON.parse({raw})[0].thread==={json.dumps(thread)}&&"
                      f"JSON.parse({raw})[0].epoch==={json.dumps(epoch)}&&JSON.parse({raw})[0].digest==={json.dumps(digest)}&&"
                      f"!{raw}.includes({json.dumps(detail['instruction'])})&&!{raw}.includes('合成原会话甲')",
                      "not exact minimal task/A/epoch digest pointer")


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
        writes=[];reads=[];task_reads=[];committed,release=Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_link(owner,thread,payload)
        def get(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path=="/api/tasks/"+task and status==200:
                task_reads.append(handler.path)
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
                self.link_pointer(task,a,old_epoch)
                # Reload in the newly served epoch; the exact old thread/task
                # IDs and digest survive, but no old plaintext title or write
                # authority is recovered from tab storage.
                self.b.act("window.oldEpochTaskDocument=true")
                self.b.expect("window.oldEpochTaskDocument===true", "old document marker missing")
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant#attach={task}")
                self.b.expect("typeof window.oldEpochTaskDocument==='undefined'&&state.ready&&"
                              f"active==={json.dumps(b)}&&state.memory_create_epoch==={json.dumps(epoch)}&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                              "document.querySelector('#taskAttachThread').textContent.includes('本机服务已经变化')&&"
                              f"document.querySelector('#taskAttachThread').textContent.includes({json.dumps(a)})", "changed-service reload recovered false authority")
                self.new_draft();self.link_pointer(task,a,old_epoch)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('无法确认原工作区')&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('未发出请求')&&"
                              "!document.querySelector('#taskAttachTray').hidden", "changed-service reload confirmed old association")
                self.link_pointer(task,a,old_epoch);self.current_b(b)
                self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(reads.count(a),before)
                self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task]);self.assertEqual(original_get(wb,b)["tasks"],[])
                # Plain /assistant recovery in a changed service may expose
                # old IDs only. Selecting it cannot query a foreign-epoch
                # task preview, old thread or use a new plain title as proof.
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
                self.b.expect("document.querySelector('#state').textContent==='已完成'&&document.querySelector('#mobileAssistantLink').getAttribute('href')==='/assistant'", "real ordinary return link missing")
                detail_before=len(task_reads);before=reads.count(a)
                self.b.act("document.querySelector('#mobileAssistantLink').click()")
                recovery=f"document.querySelector('#taskLinkRecoveryList button[data-task-link-recovery=\"{task}\"]')"
                self.b.expect(f"location.hash===''&&state.ready&&active==={json.dumps(b)}&&!!{recovery}&&"
                              f"{recovery}.closest('li').textContent.includes({json.dumps(a)})&&"
                              f"!{recovery}.closest('li').textContent.includes('合成原会话甲')&&"
                              f"{recovery}.closest('li').textContent.includes('本机服务已经变化')", "changed epoch discovery displayed a foreign current title")
                self.new_draft();self.link_pointer(task,a,old_epoch)
                self.assertEqual(len(task_reads),detail_before);self.assertEqual(reads.count(a),before)
                self.b.act(f"{recovery}.click()")
                self.b.expect("!document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#taskAttachPreview').textContent===''&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('未发出请求')", "explicit changed epoch opening queried a foreign preview")
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('无法确认原工作区')&&"
                              "document.querySelector('#taskAttachStatus').textContent.includes('未发出请求')", "changed epoch discovery attempted original link")
                self.current_b(b);self.link_pointer(task,a,old_epoch)
                self.assertEqual(len(task_reads),detail_before);self.assertEqual(reads.count(a),before);self.assertEqual(writes,[(a,{"task_id":task})])
                print("ACTUAL_WEBKIT_TASK_LINK_EPOCH old_receipt_unconfirmed=1 reload_guard=1 plain_discovery_old_ids_only=1 no_cross_epoch_preview_or_read=1 one_post=1 current_b_preserved=1",flush=True)
            finally:release.set()


    def test_actual_deadline_reload_preserves_original_a_and_cannot_bind_b(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench;epoch=self.api.request(BASE)["memory_create_epoch"]
        original_post,original_get=Workbench.link_chat_task,Workbench.chat_task_links
        writes=[];reads=[];entered,release,committed,bound_b=Event(),Event(),Event(),Event()
        def link(owner,thread,payload):
            if owner is wb:
                writes.append((thread,dict(payload)))
                if thread==a:
                    entered.set()
                    if not release.wait(30):raise AssertionError("original link not released")
                    result=original_post(owner,thread,payload);committed.set();return result
                result=original_post(owner,thread,payload)
                if thread==b:bound_b.set()
                return result
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        self.b.act(f"""{{const real=window.fetch.bind(window);window.reloadTaskTimer={{rejected:false,aborted:false,elapsed:null}};
         window.fetch=(path,opts)=>{{if(path!={json.dumps(BASE+'/threads/'+a+'/task-links')}||opts?.method!=='POST')return real(path,opts);
           const start=performance.now();return real(path,opts).catch(error=>{{
             window.reloadTaskTimer.rejected=true;window.reloadTaskTimer.aborted=opts?.signal?.aborted===true;
             window.reloadTaskTimer.elapsed=performance.now()-start;throw error;}});}};}}""")
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read):
            try:
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.held(entered);self.select_thread(b,"合成另一会话乙");self.b.spin(11)
                self.b.expect("window.reloadTaskTimer.rejected&&window.reloadTaskTimer.aborted&&window.reloadTaskTimer.elapsed>=11900&&"
                              "!document.querySelector('#taskAttachConfirm').disabled&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'", "real deadline old page did not hold original")
                self.assertEqual(original_get(wb,a)["tasks"],[]);self.assertEqual(original_get(wb,b)["tasks"],[])
                before=reads.count(a)
                # Ordinary same tab/location reload, while the old A handler
                # still has not reached real SQLite. Local active B is restored.
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant#attach={task}")
                self.b.expect("typeof window.reloadTaskTimer==='undefined'&&state.ready&&"
                              f"active==={json.dumps(b)}&&!document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#taskAttachPreview').textContent.includes('合成待关联附件')", "actual same-tab reload not ready")
                self.new_draft();self.b.spin(.15)
                self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(reads.count(a),before)
                # Baseline current page guard is gone. Exercise the actually
                # offered fresh B confirm, if present, and inspect durable B.
                self.b.act("{const button=document.querySelector('#taskAttachConfirm');"
                           "if(!button.disabled&&button.textContent==='确认关联当前会话')button.click();}")
                self.b.spin(.3)
                if len(writes)>1:
                    self.held(bound_b)
                    self.assertEqual([r['task_id'] for r in original_get(wb,b)["tasks"]],[task])
                    print("ACTUAL_BASELINE_RELOAD_RETARGET old_a_precommit=1 browser_deadline=1 b_post=1 b_durable_link=1",flush=True)
                self.assertEqual(writes,[(a,{"task_id":task})],"same-tab reload exposed irreversible B association")
                self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                              "document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')&&"
                              "document.querySelector('#taskAttachCancel').disabled&&"
                              "!document.querySelector('#taskAttachConfirm').disabled", "reload lost original read-only guard")
                self.link_pointer(task,a,epoch);self.current_b(b)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('仍未核实')&&"
                              "!document.querySelector('#taskAttachConfirm').disabled&&"
                              "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'", "empty original A read authorized another bind")
                self.link_pointer(task,a,epoch);self.assertEqual(reads.count(a),before+1);self.assertEqual(len(writes),1)
                release.set();self.held(committed)
                self.b.act("document.querySelector('#taskAttachConfirm').click()")
                self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                              "document.querySelector('#notice').textContent.includes('已核对')&&"
                              "document.querySelector('#notice').textContent.includes('合成原会话甲')&&"
                              f"!sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})", "current exact A receipt did not clear stored guard")
                self.current_b(b);self.assertEqual(reads.count(a),before+2);self.assertEqual(writes,[(a,{"task_id":task})])
                self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task]);self.assertEqual(original_get(wb,b)["tasks"],[])
                print("ACTUAL_WEBKIT_TASK_LINK_RELOAD actual_deadline=1 pointer=1 old_a_post=1 b_post=0 explicit_a_reads=2 b_draft_focus=1",flush=True)
            finally:release.set()


    def reload_handoff(self,task,thread):
        self.b.act("window.beforeLinkReload=true")
        self.b.expect("window.beforeLinkReload===true", "original page marker missing")
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant#attach={task}")
        self.b.expect("typeof window.beforeLinkReload==='undefined'&&state.ready&&"
                      f"active==={json.dumps(thread)}&&!document.querySelector('#taskAttachTray').hidden&&"
                      "!!document.querySelector('#taskAttachPreview').textContent", "same tab task handoff did not reload ready")

    def test_storage_write_clear_failure_and_digest_mismatch_never_rebind(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench;epoch=self.api.request(BASE)["memory_create_epoch"]
        original_post,original_get=Workbench.link_chat_task,Workbench.chat_task_links
        writes=[];reads=[]
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read):
            self.b.act(f"{{const put=Storage.prototype.setItem;Storage.prototype.setItem=function(key,value){{"
                       f"if(key==={json.dumps(TASK_LINK_KEY)})throw Error('synthetic storage error');return put.call(this,key,value);}};"
                       "document.querySelector('#taskAttachConfirm').click();}")
            self.b.expect("document.querySelector('#taskAttachConfirm').disabled&&"
                          "document.querySelector('#taskAttachStatus').textContent.includes('无法可靠保留')&&"
                          f"!sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})", "storage failure dispatched association")
            self.assertEqual(writes,[]);self.assertEqual(original_get(wb,a)["tasks"],[]);self.assertEqual(original_get(wb,b)["tasks"],[])
            self.reload_handoff(task,a)
            self.b.expect("!document.querySelector('#taskAttachConfirm').disabled", "healthy same-tab storage not usable")
            self.b.act(f"{{const remove=Storage.prototype.removeItem;Storage.prototype.removeItem=function(key){{"
                       f"if(key==={json.dumps(TASK_LINK_KEY)})throw Error('synthetic clear error');return remove.call(this,key);}};"
                       "document.querySelector('#taskAttachConfirm').click();}")
            self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('无法可靠清除核对编号')&&"
                          "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                          "!document.querySelector('#taskAttachTray').hidden", "failed clear lost the proven link guard")
            self.link_pointer(task,a,epoch);self.assertEqual(writes,[(a,{"task_id":task})])
            self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task])
            self.select_thread(b,"合成另一会话乙");before=reads.count(a)
            self.reload_handoff(task,b);self.new_draft();self.link_pointer(task,a,epoch)
            self.assertEqual(reads.count(a),before);self.assertEqual(len(writes),1)
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                          f"!sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})&&"
                          "document.querySelector('#notice').textContent.includes('已核对')", "healthy explicit same-epoch original read did not clear")
            self.current_b(b);self.assertEqual(reads.count(a),before+1);self.assertEqual(writes,[(a,{"task_id":task})])
            # A syntactically valid but wrong original digest cannot be used
            # as read-back confirmation even though the real A link exists.
            wrong={"kind":TASK_LINK_KIND,"task":task,"thread":a,"epoch":epoch,"digest":"0"*64}
            raw=json.dumps([wrong],separators=(',',':'))
            self.b.act(f"sessionStorage.setItem({json.dumps(TASK_LINK_KEY)},{json.dumps(raw)})")
            # The proven receipt already cleared the fragment; enter again
            # through the real Workbench link, not a same-document hash change.
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
            self.b.expect(f"document.querySelector('#state').textContent==='已完成'&&document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task}'", "original task entry missing")
            self.b.act("document.querySelector('#attachToChat').click()")
            self.b.expect(f"state.ready&&active==={json.dumps(b)}&&!document.querySelector('#taskAttachTray').hidden&&"
                          "!!document.querySelector('#taskAttachPreview').textContent", "actual handoff reopen did not restore pointer")
            self.new_draft();before=reads.count(a)
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachStatus').textContent.includes('仍未核实原任务摘要')&&"
                          "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                          f"sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})==={json.dumps(raw)}", "wrong digest cleared or rearmed association")
            self.current_b(b);self.assertEqual(reads.count(a),before);self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(original_get(wb,b)["tasks"],[])
            print("ACTUAL_WEBKIT_TASK_LINK_STORAGE failed_write_posts=0 failed_clear_guard=1 reload_exact_clear=1 wrong_digest_no_read_or_post=1",flush=True)

    def test_bounded_tab_map_keeps_unrelated_tasks_available_and_corruption_fails_closed(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench;epoch=self.api.request(BASE)["memory_create_epoch"]
        original_post,original_get=Workbench.link_chat_task,Workbench.chat_task_links
        # One already-linked original exact row plus fifteen synthetic missing
        # pointers: no fake authority or stored text, and no eviction at cap.
        original_post(wb,a,{"task_id":task})
        data=wb.status(task)
        item={"kind":TASK_LINK_KIND,"task":task,"thread":a,"epoch":epoch,"digest":sha256(json.dumps(
            [TASK_LINK_KIND,epoch,task,a,data["instruction"],data["expected"],data.get("source")],
            ensure_ascii=False,separators=(',',':')).encode()).hexdigest()}
        missing=[{"kind":TASK_LINK_KIND,"task":f"{i:032x}","thread":a,"epoch":epoch,"digest":sha256(str(i).encode()).hexdigest()} for i in range(1,16)]
        items=[item,*missing];raw=json.dumps(items,separators=(',',':'))
        fixture=TaskAlertsTests();port=self.srv.server_port
        other=fixture.new_task(port,label="另一个可独立关联任务");fixture.upload(port,other);fixture.outcome(port,other,"complete")
        third=fixture.new_task(port,label="存储损坏时禁止的独立任务");fixture.upload(port,third);fixture.outcome(port,third,"complete")
        self.select_thread(b,"合成另一会话乙")
        self.b.act(f"sessionStorage.setItem({json.dumps(TASK_LINK_KEY)},{json.dumps(raw)})")
        writes=[];reads=[]
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        def entry(task_id,caption):
            self.b.navigate(f"http://127.0.0.1:{port}/#task={task_id}")
            self.b.expect(f"document.querySelector('#state').textContent==='已完成'&&document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task_id}'", "actual workbench task entry unavailable")
            self.b.act("document.querySelector('#attachToChat').click()")
            self.b.expect(f"state.ready&&active==={json.dumps(b)}&&!document.querySelector('#taskAttachTray').hidden&&"
                          f"document.querySelector('#taskAttachPreview').textContent.includes({json.dumps(caption)})", "actual new task handoff unavailable")
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read):
            entry(other,"另一个可独立关联任务")
            self.b.expect("document.querySelector('#taskAttachConfirm').disabled&&"
                          "document.querySelector('#taskAttachStatus').textContent.includes('已达上限')&&"
                          f"sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})==={json.dumps(raw)}", "bounded map evicted old pointer or enabled new POST")
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.spin(.1);self.assertEqual(writes,[]);self.assertEqual(reads.count(a),0)
            entry(task,"合成待关联附件")
            self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&!document.querySelector('#taskAttachConfirm').disabled", "full store blocked an existing exact read")
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            remaining=json.dumps(missing,separators=(',',':'))
            self.b.expect(f"document.querySelector('#taskAttachTray').hidden&&sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})==={json.dumps(remaining)}", "one exact read removed other old pointers or failed release one slot")
            self.assertEqual(writes,[]);self.assertEqual(reads.count(a),1)
            entry(other,"另一个可独立关联任务")
            self.b.expect("!document.querySelector('#taskAttachConfirm').disabled&&document.querySelector('#taskAttachConfirm').textContent==='确认关联当前会话'", "unrelated task blocked after one slot released")
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect(f"document.querySelector('#taskAttachTray').hidden&&sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})==={json.dumps(remaining)}&&"
                          f"!!document.querySelector('#linkedTaskList a[href=\"/#task={other}\"]')", "new unrelated task erased old pointers")
            self.assertEqual(writes,[(b,{"task_id":other})]);self.assertEqual([r['task_id'] for r in original_get(wb,b)["tasks"]],[other])
            broken=json.dumps(items+[missing[0]],separators=(',',':'))
            self.b.act(f"sessionStorage.setItem({json.dumps(TASK_LINK_KEY)},{json.dumps(broken)})")
            entry(third,"存储损坏时禁止的独立任务")
            self.b.expect("document.querySelector('#taskAttachConfirm').disabled&&"
                          "document.querySelector('#taskAttachStatus').textContent.includes('无法可靠保留')&&"
                          f"sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})==={json.dumps(broken)}", "corrupt pointers overwritten to bind another task")
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.spin(.1)
            self.assertEqual(writes,[(b,{"task_id":other})]);self.assertEqual(reads.count(a),1);self.assertEqual([r['task_id'] for r in original_get(wb,b)["tasks"]],[other])
            print("ACTUAL_WEBKIT_TASK_LINK_BOUNDED capacity16=1 no_eviction=1 existing_read_frees_one=1 unrelated_post=1 corrupt_no_write=1",flush=True)


    def test_open_count_collecting_task_real_preview_and_exact_link(self):
        # The hosted Edge fixture deliberately seeds expected=None, a real
        # ordinary manual-collection task (not a zero-file text-model task).
        thread=self.api.request(BASE+"/threads",{"title":"Synthetic chosen conversation"})["id"]
        fixture=TaskAlertsTests();port=self.srv.server_port;wb=self.srv.workbench
        task=fixture.new_task(port,label="Exact synthetic attachment",expected=None)
        self.assertIsNone(wb.status(task)["expected"]);self.assertEqual(wb.status(task)["state"],"collecting")
        self.b.navigate(f"http://127.0.0.1:{port}/#task={task}")
        self.b.expect("document.querySelector('#state').textContent==='收集中'&&"
                      f"document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task}'", "actual collecting task entry unavailable")
        original_reply,original_link=Handler.reply,Workbench.link_chat_task
        observed=[];writes=[]
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path=="/api/tasks/"+task and status==200:
                observed.append((status,body["expected"],body["instruction"],body["state"]))
            return original_reply(handler,status,body,html)
        def link(owner,selected,payload):
            if owner is wb:writes.append((selected,dict(payload)))
            return original_link(owner,selected,payload)
        with patch.object(Handler,"reply",reply),patch.object(Workbench,"link_chat_task",link):
            start=monotonic();self.b.act("document.querySelector('#attachToChat').click()")
            try:
                self.b.expect("document.querySelector('#taskAttachPreview').textContent==='待关联：Exact synthetic attachment'", "real null expected preview rejected")
                self.assertLessEqual(monotonic()-start,5,"preview missed existing five-second gate")
            except AssertionError:
                if (200,None,"Exact synthetic attachment","collecting") in observed:
                    self.b.expect("document.querySelector('#taskAttachPreview').textContent===''&&"
                                  "document.querySelector('#taskAttachStatus').textContent.includes('未能核对这个本机附件任务')", "null rejection diagnostic missing")
                    print("ACTUAL_BASELINE_NULL_PREVIEW real_get200=1 expected_null=1 collecting=1 preview_empty=1 rejected=1",flush=True)
                raise
            self.assertIn((200,None,"Exact synthetic attachment","collecting"),observed)
            self.b.expect("document.querySelector('#taskAttachThread').textContent.includes('Synthetic chosen conversation')&&"
                          "!document.querySelector('#taskAttachConfirm').disabled", "valid open-count task not ready for explicit association")
            start=monotonic();self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect(f"document.querySelector('#linkedTaskList a')?.getAttribute('href')==='/#task={task}'&&"
                          "document.querySelector('#taskAttachTray').hidden", "real open-count association receipt missing")
            self.assertLessEqual(monotonic()-start,5,"real link missed existing five-second gate")
            self.assertEqual(writes,[(thread,{"task_id":task})])
            self.assertEqual(wb.chat_task_links(thread)["tasks"],[{"task_id":task,"state":"collecting"}])
            self.assertIsNone(wb.status(task)["expected"])
            self.b.expect(f"!sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})", "confirmed null association retained pending marker")
            print("ACTUAL_WEBKIT_NULL_PREVIEW real_get200=1 expected_null=1 exact_preview_under5=1 exact_link_under5=1 one_post=1",flush=True)


    def test_open_count_lost_link_then_manual_seal_same_digest_exact_read(self):
        a,b=[self.api.request(BASE+"/threads",{"title":title})["id"]
             for title in ("合成原会话甲","合成另一会话乙")]
        fixture=TaskAlertsTests();port=self.srv.server_port;wb=self.srv.workbench
        task=fixture.new_task(port,label="合成待关联附件",expected=None)
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.b.navigate(f"http://127.0.0.1:{port}/#task={task}")
        self.b.expect("document.querySelector('#state').textContent==='收集中'&&"
                      f"document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task}'", "open manual-count task entry missing")
        self.b.act("document.querySelector('#attachToChat').click()")
        self.b.expect("document.querySelector('#taskAttachPreview').textContent==='待关联：合成待关联附件'", "open-count preview missing")
        self.select_thread(a,"合成原会话甲")
        self.b.expect("!document.querySelector('#taskAttachConfirm').disabled", "open-count association not ready")
        original_post,original_get,original_reply=Workbench.link_chat_task,Workbench.chat_task_links,Handler.reply
        writes=[];reads=[];lost=Event()
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:reads.append(thread)
            return original_get(owner,thread)
        def drop(handler,status,body,html=False):
            if (handler.server is self.srv and handler.command=="POST" and status==200 and
                    handler.path==BASE+"/threads/"+a+"/task-links"):
                lost.set();handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            return original_reply(handler,status,body,html)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read),patch.object(Handler,"reply",drop):
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.held(lost)
            self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                          "!document.querySelector('#taskAttachConfirm').disabled", "lost valid null-count receipt not protected")
            self.link_pointer(task,a,epoch)
            self.assertEqual(writes,[(a,{"task_id":task})]);self.assertEqual(original_get(wb,a)["tasks"],[{"task_id":task,"state":"collecting"}])
            self.select_thread(b,"合成另一会话乙")
            # Genuine manual collection -> upload -> start. The real Inbox
            # seals state, not count; the original null digest stays exact.
            fixture.upload(port,task)
            self.assertIsNone(wb.status(task)["expected"]);self.assertEqual(wb.status(task)["state"],"collecting")
            fixture.request(port,f"/api/tasks/{task}/start",{});fixture.outcome(port,task,"complete")
            self.assertIsNone(wb.status(task)["expected"]);self.link_pointer(task,a,epoch)
            before=reads.count(a)
            self.reload_handoff(task,b);self.new_draft();self.link_pointer(task,a,epoch)
            self.assertEqual(reads.count(a),before);self.assertEqual(writes,[(a,{"task_id":task})])
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachTray').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已核对')&&"
                          "document.querySelector('#notice').textContent.includes('合成原会话甲')&&"
                          f"!sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})", "sealed null task could not verify original exact pointer")
            self.current_b(b);self.assertEqual(reads.count(a),before+1);self.assertEqual(writes,[(a,{"task_id":task})])
            self.assertEqual(original_get(wb,a)["tasks"],[{"task_id":task,"state":"complete"}]);self.assertEqual(original_get(wb,b)["tasks"],[])
            print("ACTUAL_WEBKIT_NULL_SEAL original_null_digest=1 stored_link=1 sealed_still_null=1 exact_read=1 one_post=1 b_preserved=1",flush=True)


    def test_plain_assistant_return_discovers_two_pending_original_links_without_ids(self):
        a,b,task=self.setup_handoff();wb=self.srv.workbench;port=self.srv.server_port
        c=self.api.request(BASE+"/threads",{"title":"合成第三会话丙"})["id"]
        epoch=self.api.request(BASE)["memory_create_epoch"]
        fixture=TaskAlertsTests()
        second=fixture.new_task(port,label="另一条待核对关联附件");fixture.upload(port,second);fixture.outcome(port,second,"complete")
        original_post,original_get,original_reply=Workbench.link_chat_task,Workbench.chat_task_links,Handler.reply
        writes=[];link_reads=[];task_reads=[];lost=[]
        def link(owner,thread,payload):
            if owner is wb:writes.append((thread,dict(payload)))
            return original_post(owner,thread,payload)
        def read(owner,thread):
            if owner is wb:link_reads.append(thread)
            return original_get(owner,thread)
        def drop(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="GET" and handler.path in ("/api/tasks/"+task,"/api/tasks/"+second) and status==200:
                    task_reads.append(handler.path)
                if (handler.command=="POST" and status==200 and handler.path in
                        (BASE+"/threads/"+a+"/task-links",BASE+"/threads/"+c+"/task-links")):
                    lost.append(body["task_id"]);handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            return original_reply(handler,status,body,html)
        def pointer(task_id,thread):
            data=wb.status(task_id)
            return {"kind":TASK_LINK_KIND,"task":task_id,"thread":thread,"epoch":epoch,"digest":sha256(json.dumps(
                [TASK_LINK_KIND,epoch,task_id,thread,data["instruction"],data["expected"],data.get("source")],
                ensure_ascii=False,separators=(',',':')).encode()).hexdigest()}
        def stored(items):
            raw=f"sessionStorage.getItem({json.dumps(TASK_LINK_KEY)})"
            expected=json.dumps(items,separators=(',',':')) if items else None
            self.b.expect(f"{raw}==={json.dumps(expected)}", "stored exact custody not retained/cleared correctly")
        def entry(task_id,caption):
            self.b.navigate(f"http://127.0.0.1:{port}/#task={task_id}")
            self.b.expect(f"document.querySelector('#state').textContent==='已完成'&&document.querySelector('#attachToChat').getAttribute('href')==='/assistant#attach={task_id}'", "real workbench link missing")
            self.b.act("document.querySelector('#attachToChat').click()")
            self.b.expect(f"state.ready&&!document.querySelector('#taskAttachTray').hidden&&document.querySelector('#taskAttachPreview').textContent.includes({json.dumps(caption)})", "actual task handoff preview missing")
        def recover(task_id):
            return f"document.querySelector('#taskLinkRecoveryList button[data-task-link-recovery=\"{task_id}\"]')"
        first_pointer,second_pointer=pointer(task,a),pointer(second,c)
        with patch.object(Workbench,"link_chat_task",link),patch.object(Workbench,"chat_task_links",read),patch.object(Handler,"reply",drop):
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&!document.querySelector('#taskAttachConfirm').disabled", "first real lost receipt not retained")
            stored([first_pointer]);self.select_thread(b,"合成另一会话乙")
            entry(second,"另一条待核对关联附件");self.select_thread(c,"合成第三会话丙")
            self.b.expect("!document.querySelector('#taskAttachConfirm').disabled", "unrelated task not available")
            self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&!document.querySelector('#taskAttachConfirm').disabled", "second actual lost receipt not retained")
            stored([first_pointer,second_pointer]);self.select_thread(b,"合成另一会话乙")
            self.assertEqual(writes,[(a,{"task_id":task}),(c,{"task_id":second})]);self.assertEqual(lost,[task,second])
            self.assertEqual([r['task_id'] for r in original_get(wb,a)["tasks"]],[task]);self.assertEqual([r['task_id'] for r in original_get(wb,c)["tasks"]],[second]);self.assertEqual(original_get(wb,b)["tasks"],[])
            # Ordinary user returns from Workbench via the actual header link,
            # not /assistant#attach=... or a task ID memorized by the test.
            self.b.navigate(f"http://127.0.0.1:{port}/#task={second}")
            self.b.expect("document.querySelector('#state').textContent==='已完成'&&document.querySelector('#mobileAssistantLink').getAttribute('href')==='/assistant'", "ordinary return link not ready")
            before_tasks=len(task_reads);before_a=link_reads.count(a);before_c=link_reads.count(c)
            self.b.act("document.querySelector('#mobileAssistantLink').click()")
            self.b.expect(f"location.pathname==='/assistant'&&location.hash===''&&state.ready&&active==={json.dumps(b)}&&document.querySelector('#taskAttachTray').hidden", "actual plain assistant return not ready")
            self.new_draft();stored([first_pointer,second_pointer])
            self.assertEqual(len(task_reads),before_tasks);self.assertEqual(link_reads.count(a),before_a);self.assertEqual(link_reads.count(c),before_c)
            try:
                self.b.expect(f"document.querySelector('#taskLinkRecoveryTray')?.hidden===false&&!!{recover(task)}&&!!{recover(second)}", "plain assistant hides both saved original associations")
            except AssertionError:
                self.b.expect("document.querySelector('#taskAttachTray').hidden&&!document.querySelector('#taskLinkRecoveryTray')&&taskLinkPointers.size===2", "actual inaccessible-state witness missing")
                print("ACTUAL_BASELINE_ORPHANED_LINKS ordinary_no_fragment=1 durable_original_associations=2 saved_pointers=2 visible_recovery=0",flush=True)
                raise
            # Discover and inspect one original. Opening the read-only picker
            # is the first permitted task detail read, not an association GET.
            self.b.expect(f"{recover(task)}.closest('li').textContent.includes('合成原会话甲')&&{recover(second)}.closest('li').textContent.includes('合成第三会话丙')", "original thread identities not discoverable")
            self.b.act(f"{recover(task)}.focus()")
            self.b.expect(f"document.activeElement==={recover(task)}", "saved task recovery was not keyboard-focusable")
            press_return(self.b.view)
            self.b.expect("document.activeElement.id==='taskAttachTitle'&&"
                          "document.querySelector('#taskAttachPreview').textContent.includes('合成待关联附件')&&"
                          "document.querySelector('#taskAttachThread').textContent.includes('合成原会话甲')&&"
                          "document.querySelector('#taskAttachConfirm').textContent==='仅核对原会话关联'&&"
                          "!document.querySelector('#taskAttachConfirm').disabled", "selected original pointer did not open read-only preview")
            self.assertEqual(task_reads[before_tasks:],["/api/tasks/"+task]);self.assertEqual(link_reads.count(a),before_a);self.assertEqual(link_reads.count(c),before_c)
            self.b.act("document.querySelector('#taskAttachBack').focus()")
            self.b.expect("document.activeElement.id==='taskAttachBack'", "back to custody list not keyboard-focusable")
            press_return(self.b.view)
            self.b.expect(f"document.querySelector('#taskAttachTray').hidden&&!!{recover(task)}&&!!{recover(second)}&&document.activeElement==={recover(task)}", "back discarded pending pointer or failed exact keyboard focus restoration")
            stored([first_pointer,second_pointer]);self.assertEqual(len(writes),2)
            self.b.act(f"{recover(second)}.click()")
            self.b.expect("document.querySelector('#taskAttachPreview').textContent.includes('另一条待核对关联附件')&&"
                          "document.querySelector('#taskAttachThread').textContent.includes('合成第三会话丙')&&"
                          "!document.querySelector('#taskAttachConfirm').disabled", "second original pointer could not be selected")
            self.b.expect("document.querySelector('#prompt').value==='乙的尚未发送新内容'", "selecting a saved pointer erased unrelated draft")
            self.new_draft();self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect(f"document.querySelector('#taskAttachTray').hidden&&!!{recover(task)}&&!{recover(second)}&&"
                          "document.querySelector('#notice').textContent.includes('合成第三会话丙')", "exact second read removed the wrong pointer")
            stored([first_pointer]);self.current_b(b)
            self.assertEqual(link_reads.count(c),before_c+1);self.assertEqual(link_reads.count(a),before_a)
            self.b.act(f"{recover(task)}.click()")
            self.b.expect("document.querySelector('#taskAttachPreview').textContent.includes('合成待关联附件')&&!document.querySelector('#taskAttachConfirm').disabled", "remaining pointer not recoverable")
            self.new_draft();self.b.act("document.querySelector('#taskAttachConfirm').click()")
            self.b.expect("document.querySelector('#taskAttachTray').hidden&&document.querySelector('#taskLinkRecoveryTray').hidden&&"
                          "document.querySelector('#notice').textContent.includes('合成原会话甲')", "last explicit original read not settled")
            stored([]);self.current_b(b)
            self.assertEqual(task_reads[before_tasks:],["/api/tasks/"+task,"/api/tasks/"+second,"/api/tasks/"+task])
            self.assertEqual(link_reads.count(a),before_a+1);self.assertEqual(link_reads.count(c),before_c+1)
            self.assertEqual(writes,[(a,{"task_id":task}),(c,{"task_id":second})]);self.assertEqual(original_get(wb,b)["tasks"],[])
            print("ACTUAL_WEBKIT_TASK_LINK_RECOVERY ordinary_plain=1 two_originals=1 auto_reads=0 explicit_task_previews=3 exact_reads=2 extra_posts=0 b_draft_focus=1 keyboard_focus=1",flush=True)


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(TaskLinkReceipt(name) for name in (
        "test_precommit_lost_a_cannot_retarget_to_b_and_only_exact_original_read",
        "test_genuine_post_receipt_releases_exact_href_before_list_and_preserves_link_focus",
        "test_real_deadline_precommit_keeps_original_a_while_b_active",
        "test_genuine_late_a_receipt_does_not_navigate_b_or_clear_b_draft",
        "test_service_epoch_change_prevents_old_a_receipt_or_later_read_from_confirming",
        "test_actual_deadline_reload_preserves_original_a_and_cannot_bind_b",
        "test_storage_write_clear_failure_and_digest_mismatch_never_rebind",
        "test_bounded_tab_map_keeps_unrelated_tasks_available_and_corruption_fails_closed",
        "test_open_count_collecting_task_real_preview_and_exact_link",
        "test_open_count_lost_link_then_manual_seal_same_digest_exact_read",
        "test_plain_assistant_return_discovers_two_pending_original_links_without_ids"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
