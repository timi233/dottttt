"""Real private WebKitGTK + SQLite/loopback exact paired followup creation."""
from hashlib import sha256
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from assistant_api import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler

ROUTE=BASE+"/followups"
KEY="dottttt.review-create.followups.v1"
TEXT="  同名合成跟进  "
STEP="  同样的下一步  "
TIME="2099-06-01T10:00"


class FollowupCreate(DashboardPollWebKit):
    def fill(self,text=TEXT,step=STEP,time=TIME):
        self.b.act("document.querySelector('#followupPanel').open=true")
        for key,value in (("followText",text),("followStep",step),("followTime",time)):
            self.b.act(f"{{const f=document.getElementById({json.dumps(key)});"
                       f"f.value={json.dumps(value)};f.dispatchEvent(new Event('input',{{bubbles:true}}));}}")

    def fields(self,text,step,time):
        self.b.expect("&&".join(f"document.getElementById({json.dumps(k)}).value==={json.dumps(v)}"
                                for k,v in (("followText",text),("followStep",step),("followTime",time))),
                      "followup editor was overwritten")

    def submit(self):
        self.b.act("document.querySelector('#followupForm button').click()")

    def check(self):
        self.b.act("document.querySelector('#followupReviewCheck').click()")

    def poll(self):
        self.b.act("window.followPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.followPollDone=true)")
        self.b.expect("window.followPollDone===true","ordinary overview did not finish")

    def pointer(self,row):
        raw=f"sessionStorage.getItem({json.dumps(KEY)})"
        digest=sha256(json.dumps(["followups",row["text"],row["next_step"],row["due_at"]],
                                 ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        self.b.expect(f"!!{raw}&&Object.keys(JSON.parse({raw})).sort().join(',')==='digest,epoch,id,kind'&&"
                      f"JSON.parse({raw}).id==={json.dumps(row['id'])}&&JSON.parse({raw}).kind==='followups'&&"
                      f"JSON.parse({raw}).epoch===state.memory_create_epoch&&"
                      f"JSON.parse({raw}).digest==={json.dumps(digest)}&&!{raw}.includes({json.dumps(row['text'])})&&"
                      f"!{raw}.includes({json.dumps(row['next_step'])})&&"
                      "!document.querySelector('#followupReviewPending').hidden","not a minimal exact tab pointer")
        if row.get("reminder_id"):
            self.b.expect(f"!{raw}.includes({json.dumps(row['reminder_id'])})&&!{raw}.includes({json.dumps(row['due_at'])})",
                          "linked plan or original timing leaked to tab storage")

    def card(self,area,ident):
        return f"document.querySelector('#{area}s li[data-{area}-id={json.dumps(ident)}]')"

    def pending_cards(self,f,plan,sibling):
        a,b,c,d=self.card("followup",f["id"]),self.card("reminder",plan["id"]),self.card("followup",sibling["id"]),self.card("reminder",sibling["reminder_id"])
        self.b.expect(f"{a}?.textContent.includes('创建回执待核对')&&!{a}.querySelector('button')&&"
                      f"{b}?.textContent.includes('关联跟进创建回执待核对')&&!{b}.querySelector('button')&&"
                      f"{c}?.querySelector('button')", "pending exact pair exposed change controls or hid sibling")
        self.b.expect(f"!!{d}&&!{d}.textContent.includes('创建回执待核对')","same-name sibling plan mistaken for pending ID")

    def terminal_cards(self,f,r,sibling,original_alert,sibling_alert):
        a,b,c=self.card("followup",f["id"]),self.card("reminder",r["id"]),self.card("followup",sibling["id"])
        self.b.expect(f"{a}?.textContent.includes('已完成')&&!{a}.querySelector('button')&&"
                      f"{b}?.textContent.includes('已触发')&&!{b}.querySelector('button')&&"
                      f"{c}?.querySelector('button')&&"
                      f"!state.alerts.some(a=>a.id==={json.dumps(original_alert['id'])})&&"
                      f"state.alerts.some(a=>a.id==={json.dumps(sibling_alert['id'])})&&"
                      "document.querySelectorAll('#alerts li.record').length===1",
                      "verified finished pair or exact sibling notice overwritten")

    def test_timed_lost_reload_pending_link_stale_exact_terminal_and_sibling_alert(self):
        self.fill()
        writes,reads=[],[]
        mode=None;stale=None;original_alert=None
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and status==200 and "followup" in body:
                    writes.append(body);handler.connection.shutdown(socket.SHUT_RDWR)
                    handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/") and status==200:
                    reads.append(handler.path)
                    if mode=="wronglink":
                        body={"followup":{**body["followup"],"reminder_id":sibling["reminder_id"]},
                              "reminder":{**body["reminder"],"id":sibling["reminder_id"]}}
                    elif mode=="old":
                        body=writes[0]
                    elif mode=="terminal":
                        body={**body,"followup":{**body["followup"],"completed_at":"2098-01-01T00:00:00.000000+00:00"}}
                if handler.command=="GET" and handler.path==BASE and stale is not None:
                    body={**body,"followups":[row for row in body["followups"] if row["id"]!=f["id"]],
                          "reminders":[row for row in body["reminders"] if row["id"]!=plan["id"]]}
                    if stale=="old":
                        body["followups"].append(f);body["reminders"].append(plan)
                    if stale=="wrong":
                        body["followups"].append({**f,"next_step":"different"})
                        body["reminders"].append({**plan,"text":"different"})
                    if stale=="sibling-link":
                        body["followups"].append({**f,"reminder_id":sibling["reminder_id"],"created_at":sibling["created_at"]})
                    if original_alert is not None:body["alerts"].append(original_alert)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进保存未确认')&&"
                          "!document.querySelector('#followupForm button').disabled","lost create not flagged")
            [pair]=writes;f,plan=pair["followup"],pair["reminder"]
            self.pointer(f);self.fields(TEXT,STEP,TIME)
            sibling=self.api.request(ROUTE,{"text":f["text"],"next_step":f["next_step"],"due_at":f["due_at"]})
            self.assertNotEqual(sibling["reminder_id"],plan["id"])
            # A forged duplicate association with fully matching caption,
            # target time and sibling created_at must not park the sibling's
            # real reminder as if it were this pending operation's link.
            stale="sibling-link"
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("window.testPoll&&document.querySelector('#send:not(:disabled)')&&"
                          "document.querySelector('#followupPanel').open","reload did not open original pointer")
            self.pointer(f);self.fields("","","")
            sibling_plan=self.card("reminder",sibling["reminder_id"])
            self.b.expect(f"{sibling_plan}?.querySelector('button')&&"
                          f"!{sibling_plan}.textContent.includes('创建回执待核对')",
                          "duplicate association hid an unrelated sibling plan")
            stale=None;self.poll()
            self.pending_cards(f,plan,sibling)
            self.assertEqual((len(writes),len(reads)),(1,0))
            self.fill();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原创建编号')",
                          "repeat bypassed pending exact read")
            self.assertEqual(len(writes),1)
            # Two identical-caption synthetic plans genuinely fire together.
            # Only the exact followup later completed dismisses its notification.
            self.srv.assistant.store.tick(f["due_at"])
            alerts={r["reminder_id"]:r for r in self.srv.assistant.store.alerts()}
            original_alert,sibling_alert=alerts[plan["id"]],alerts[sibling["reminder_id"]]
            self.poll()
            self.b.expect("document.querySelectorAll('#alerts li.record').length===2",
                          "pending create incorrectly hid an already fired alert")
            self.api.request(ROUTE,{"id":f["id"],"complete":True})
            terminal=self.srv.assistant.store.followup_receipt(f["id"])
            self.assertEqual((terminal["followup"]["state"],terminal["reminder"]["state"]),("done","fired"))
            self.poll() # actual newer terminal observation, not an exact confirmation
            # Both current overview and subsequent direct GET can arrive late.
            # Previously observed terminal pair is a denial boundary, not a
            # shortcut to confirm or reopen the older incoming exact pair.
            stale="old";self.poll();self.pending_cards(f,plan,sibling)
            for fault in ("wronglink","old","terminal"):
                mode=fault;self.check()
                self.b.expect("document.querySelector('#notice').textContent.includes('未确认保存')&&"
                              "!document.querySelector('#followupReviewCheck').disabled",
                              "wrong association, older receipt or contradictory terminal accepted")
                self.pointer(f);self.pending_cards(f,plan,sibling)
            mode=None;self.check()
            self.b.expect("document.querySelector('#followupReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已按原编号核对')",
                          "exact terminal pair did not recover")
            self.fields(TEXT,STEP,TIME);self.terminal_cards(f,plan,sibling,original_alert,sibling_alert)
            for conflict in ("missing","wrong","old"):
                stale=conflict;self.poll();self.terminal_cards(f,plan,sibling,original_alert,sibling_alert)
            stale=None;self.poll()
            self.b.expect("!document.querySelector('#listSyncStatus').textContent","matching pair failed to settle")
            self.terminal_cards(f,plan,sibling,original_alert,sibling_alert)
        self.assertEqual(reads,[(ROUTE+"/"+f["id"]+"/epoch/"+self.srv.assistant._memory_create_epoch)]*4)
        self.assertEqual(len(writes),1)
        self.assertEqual(self.srv.assistant.store.followup_receipt(f["id"]),terminal)
        self.assertEqual(self.srv.assistant.store.alerts(),[sibling_alert])
        self.assertEqual(len(self.srv.assistant.store.followups()),2)

    def test_identically_reentered_draft_survives_read_only_reconciliation(self):
        # Two editing acts can have the same title, text and time (templates,
        # recurring work). A READ of the old create cannot consume a later edit.
        self.fill();writes=[];reads=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and status==200:
                    writes.append(body);handler.connection.shutdown(socket.SHUT_RDWR)
                    handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/") and status==200:
                    reads.append(handler.path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进保存未确认')&&"
                          "!document.querySelector('#followupForm button').disabled","lost create not flagged")
            f=writes[0]["followup"];self.pointer(f)
            # Explicitly clear and repaste the user's template before
            # pressing the read-only recovery control. These are normal WebKit
            # editor commands that emit input, not mutations of receipt state.
            self.b.act("const f=document.getElementById('followStep');f.focus();f.select();"
                       "document.execCommand('delete');document.execCommand('insertText',false,"+
                       json.dumps(STEP)+");f.setSelectionRange(2,5)")
            self.fields(TEXT,STEP,TIME)
            self.check()
            self.b.expect("document.querySelector('#followupReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已按原编号核对')",
                          "read-only reconciliation did not settle the old create")
            self.fields(TEXT,STEP,TIME)
            self.b.expect("$('followStep').selectionStart===2&&$('followStep').selectionEnd===5&&"
                          "$('notice').textContent.includes('尚未提交')",
                          "replacement draft or its selection was consumed by the old receipt")
        self.assertEqual(len(writes),1)
        self.assertEqual(reads,[ROUTE+"/"+f["id"]+"/epoch/"+self.srv.assistant._memory_create_epoch])
        self.assertEqual(self.srv.assistant.store.followups(),[f])
        self.assertEqual(self.srv.assistant.store.reminders(),[writes[0]["reminder"]])

    def test_untimed_lost_exact_read_and_explicit_distinct_new_create(self):
        self.fill(time="");writes=[];reads=[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and status==200 and "followup" in body:
                    writes.append(body)
                    if len(writes)==1:
                        handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/") and status==200:
                    reads.append(handler.path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进保存未确认')","untimed lost create not flagged")
            f=writes[0]["followup"];self.pointer(f)
            self.assertIsNone(writes[0]["reminder"])
            self.b.act("window.confirm=q=>false;document.querySelector('#followupReviewForget').click()")
            self.pointer(f)
            self.check()
            self.b.expect("document.querySelector('#followupReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已按原编号核对')","untimed exact read not accepted")
            self.fields("","","")
            self.fill(time="");self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进已记录')&&"
                          "!document.querySelector('#followupForm button').disabled","new identical untimed form not saved")
        first,second=writes
        self.assertEqual(reads,[ROUTE+"/"+f["id"]+"/epoch/"+self.srv.assistant._memory_create_epoch])
        self.assertNotEqual(first["followup"]["id"],second["followup"]["id"])
        self.assertIsNone(second["reminder"])
        self.assertEqual(self.srv.assistant.store.reminders(),[])
        self.assertEqual(len(self.srv.assistant.store.followups()),2)

    def test_missing_after_reload_only_read_then_abandon_new_timed_request(self):
        self.fill();writes=[];reads=[]
        orig=AssistantAPI.handle
        def withhold(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path==ROUTE and "request_id" in payload:
                writes.append(dict(payload))
                if len(writes)==1:raise ValueError("synthetic withheld")
            if api is self.srv.assistant and method=="GET" and path.startswith(ROUTE+"/"):
                reads.append(path)
            return orig(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",withhold):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进保存未确认')","missing request accepted")
            [p]=writes;self.pointer({**p,"id":p["request_id"]})
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("document.querySelector('#followupReviewPending:not([hidden])')&&window.testPoll","missing pointer vanished")
            self.fields("","","");self.assertEqual(reads,[])
            self.check()
            self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实此编号')&&"
                          "!document.querySelector('#followupReviewCheck').disabled","missing exact read fabricated absence")
            self.fill();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原创建编号')","missing ID allowed repost")
            self.assertEqual(writes,[p])
            self.b.act("window.confirm=q=>true;document.querySelector('#followupReviewForget').click()")
            self.b.expect("document.querySelector('#followupReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('未删除、撤回或新建')","explicit abandon changed data")
            self.assertEqual(self.srv.assistant.store.followups(),[])
            self.assertEqual(self.srv.assistant.store.reminders(),[])
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进已记录')","new explicit create failed")
        first,second=writes;self.assertNotEqual(first["request_id"],second["request_id"])
        self.assertEqual({k:v for k,v in first.items() if k!="request_id"},{k:v for k,v in second.items() if k!="request_id"})
        self.assertEqual(reads,[ROUTE+"/"+first["request_id"]+"/epoch/"+self.srv.assistant._memory_create_epoch])
        self.assertEqual(len(self.srv.assistant.store.followups()),1)
        self.assertEqual(len(self.srv.assistant.store.reminders()),1)

    def test_late_long_linked_body_releases_pair_without_overwriting_new_editor(self):
        long_step="合成下一步"*210 # >1000 but valid <=2048
        self.fill(step=long_step);entered,release=Event(),Event();writes=[]
        original=Handler.reply
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE and status==200:
                writes.append(body);entered.set()
                if not release.wait(20):raise AssertionError("synthetic response not released")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",hold):
            try:
                self.submit();self.held(entered)
                [pair]=writes;f,r=pair["followup"],pair["reminder"]
                self.pointer(f);self.assertGreater(len(r["text"]),1000)
                self.fill("Next draft","Another step","2099-06-02T11:30")
                self.pause_list.set();release.set();self.held(self.list_held)
                self.fields("Next draft","Another step","2099-06-02T11:30")
                fc,rc=self.card("followup",f["id"]),self.card("reminder",r["id"])
                self.b.expect(f"{fc}?.textContent.includes({json.dumps(long_step)})&&{rc}?.textContent.includes({json.dumps(r['text'])})&&"
                              "document.querySelector('#notice').textContent.includes('跟进已记录')&&"
                              "document.querySelector('#notice').textContent.includes('尚未提交')&&"
                              "!document.querySelector('#followupForm button').disabled",
                              "exact linked pair lost to list outage or long derived body")
            finally:release.set();self.release_list.set()
            self.b.expect("document.querySelector('#notice').textContent.includes('其他变化暂未核对')","list failure erased exact pair")
        self.assertEqual(self.srv.assistant.store.followups(),[f])
        self.assertEqual(self.srv.assistant.store.reminders(),[r])

if __name__=="__main__":
    private_display()
    names=("test_identically_reentered_draft_survives_read_only_reconciliation",
           "test_timed_lost_reload_pending_link_stale_exact_terminal_and_sibling_alert",
           "test_untimed_lost_exact_read_and_explicit_distinct_new_create",
           "test_missing_after_reload_only_read_then_abandon_new_timed_request",
           "test_late_long_linked_body_releases_pair_without_overwriting_new_editor")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(FollowupCreate(n) for n in names)).wasSuccessful())
