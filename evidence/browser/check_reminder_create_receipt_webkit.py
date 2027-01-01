"""Real private WebKitGTK and ordinary loopback/SQLite reminder create receipts."""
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

ROUTE=BASE+"/reminders"
KEY="dottttt.review-create.reminders.v1"
TEXT="  合成提醒｜仅保存一次  "
TIME="2099-06-01T10:00"


class ReminderCreate(DashboardPollWebKit):
    def fill(self,text=TEXT,time=TIME):
        self.b.act("document.querySelector('#reminderPanel').open=true")
        for key,value in (("remText",text),("remTime",time)):
            self.b.act(f"{{const f=document.getElementById({json.dumps(key)});"
                       f"f.value={json.dumps(value)};f.dispatchEvent(new Event('input',{{bubbles:true}}));}}")

    def click_submit(self):
        self.b.act("document.querySelector('#remForm button').click()")

    def expect_fields(self,text,time):
        self.b.expect(f"document.querySelector('#remText').value==={json.dumps(text)}&&"
                      f"document.querySelector('#remTime').value==={json.dumps(time)}", "editor contents changed")

    def pending(self,record):
        raw=f"sessionStorage.getItem({json.dumps(KEY)})"
        digest=sha256(json.dumps(["reminders",record["text"],record["due_at"]],
                                 ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        self.b.expect(f"!!{raw}&&Object.keys(JSON.parse({raw})).sort().join(',')==='digest,epoch,id,kind'&&"
                      f"JSON.parse({raw}).id==={json.dumps(record['id'])}&&"
                      f"JSON.parse({raw}).epoch===state.memory_create_epoch&&"
                      f"JSON.parse({raw}).kind==='reminders'&&JSON.parse({raw}).digest==={json.dumps(digest)}&&"
                      f"!{raw}.includes({json.dumps(record['text'])})&&!{raw}.includes({json.dumps(record['due_at'])})&&"
                      "!document.querySelector('#reminderReviewPending').hidden",
                      "stored marker not the exact minimal digest pointer")

    def card(self,record):
        return f"document.querySelector('#reminders li[data-reminder-id={json.dumps(record['id'])}]')"

    def poll(self):
        self.b.act("window.remPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.remPollDone=true)")
        self.b.expect("window.remPollDone===true","ordinary list refresh did not finish")

    def cancelled(self,record):
        card=self.card(record)
        self.b.expect(f"{card}?.textContent.includes('已取消')&&!{card}.querySelector('button')&&"
                      f"{card}.textContent.includes({json.dumps(record['text'])})",
                      "terminal receipt overwritten or offered unsafe cancellation")

    def test_lost_create_reload_exact_check_and_terminal_overview_conflicts(self):
        self.fill()
        writes,reads=[],[]
        overview=None; reject_exact=2
        original=Handler.reply
        def fault(handler,status,body,html=False):
            nonlocal reject_exact
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and body.get("state")=="scheduled":
                    self.assertEqual(status,200);writes.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/"):
                    reads.append(handler.path)
                    self.assertEqual(status,200)
                    if reject_exact:
                        body={**body,**({"due_at":"2098-01-01T00:00:00.000000+00:00"} if reject_exact==2
                                         else {"id":"f"*32})}
                        reject_exact-=1
                if handler.command=="GET" and handler.path==BASE and overview is not None and writes:
                    if overview=="missing":
                        body={**body,"reminders":[]}
                    else:
                        body={**body,"reminders":[{**r,**overview} if r["id"]==writes[0]["id"] else r
                                                   for r in body["reminders"]]}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",fault):
            self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒保存未确认')&&"
                          "!document.querySelector('#remForm button').disabled","lost create did not preserve unknown state")
            [record]=writes;self.pending(record);self.expect_fields(TEXT,TIME)
            self.assertEqual(reads,[])
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("window.testPoll&&document.querySelector('#send:not(:disabled)')&&"
                          "document.querySelector('#reminderPanel').open&&"
                          f"document.querySelector('#reminderReviewId').textContent==={json.dumps(record['id'])}",
                          "same-tab reload failed to expose pending pointer")
            self.pending(record);self.expect_fields("","")
            card=self.card(record)
            self.b.expect(f"{card}?.textContent.includes('创建回执待核对')&&!{card}.querySelector('button')",
                          "overview substituted for exact outstanding create receipt")
            self.assertEqual((len(writes),len(reads)),(1,0))
            self.fill();self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原创建编号')",
                          "repeat after reload bypassed exact read")
            self.assertEqual(len(writes),1)
            # The separate local owner really withdraws the previously saved
            # plan before the browser gets its initial create receipt.
            self.api.request(ROUTE,{"id":record["id"],"cancel":True})
            for _ in range(2):
                self.b.act("document.querySelector('#reminderReviewCheck').click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('摘要不匹配')&&"
                              "!document.querySelector('#reminderReviewPending').hidden&&"
                              "!document.querySelector('#reminderReviewCheck').disabled",
                              "wrong exact GET was accepted")
                self.pending(record);self.assertEqual(len(writes),1)
            # Two independently valid terminal states cannot both
            # describe the same immutable plan; never select one silently.
            for conflict in ({"state":"fired","cancelled_at":None},
                             {"state":"cancelled","cancelled_at":"2098-01-01T00:00:00.000000+00:00"}):
                overview=conflict;self.poll()
                self.b.act("document.querySelector('#reminderReviewCheck').click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('终态冲突')&&"
                              "!document.querySelector('#reminderReviewCheck').disabled",
                              "conflicting terminal state nevertheless verified")
                self.pending(record);self.assertEqual(len(writes),1)
            overview={"state":"scheduled","cancelled_at":None}
            self.poll()
            self.b.act("document.querySelector('#reminderReviewCheck').click()")
            self.b.expect("document.querySelector('#reminderReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('已按原编号核对')&&"
                          f"!sessionStorage.getItem({json.dumps(KEY)})", "matching terminal receipt not accepted")
            # The editor was independently filled after reload. Checking the old
            # plan cannot claim or erase this draft, even when text/time match.
            self.cancelled(record);self.expect_fields(TEXT,TIME)
            self.b.expect("document.querySelector('#notice').textContent.includes('尚未提交')",
                          "same-valued new draft was misreported as saved")
            for conflict in ("missing",{"text":"different"},{"due_at":"2098-01-01T00:00:00.000000+00:00"},
                             {"created_at":"2098-01-01T00:00:00.000000+00:00"}, {"state":"fired","cancelled_at":None}):
                overview=conflict;self.poll();self.cancelled(record)
            overview=None;self.poll()
            self.b.expect("!document.querySelector('#listSyncStatus').textContent","matching current list did not settle")
        self.assertEqual(reads,[ROUTE+"/"+record["id"]+"/epoch/"+self.srv.assistant._memory_create_epoch]*5)
        self.assertEqual(len(writes),1)
        [final]=self.api.request(BASE)["reminders"]
        self.assertEqual((final["id"],final["state"]),(record["id"],"cancelled"))
        self.assertEqual(self.api.request(BASE)["alerts"],[])

    def test_explicit_abandon_does_not_cancel_and_identical_new_create_is_distinct(self):
        self.fill();writes=[]
        original=Handler.reply
        def fault(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE:
                self.assertEqual(status,200);writes.append(body)
                if len(writes)==1:
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",fault):
            self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒保存未确认')","lost create not flagged")
            self.pending(writes[0]);self.expect_fields(TEXT,TIME)
            self.b.act("window.confirm=q=>false;document.querySelector('#reminderReviewForget').click()")
            self.pending(writes[0])
            self.b.act("window.confirm=q=>true;document.querySelector('#reminderReviewForget').click()")
            self.b.expect("document.querySelector('#reminderReviewPending').hidden&&"
                          "document.querySelector('#notice').textContent.includes('未撤回、删除或创建')",
                          "explicit abandon issued a change")
            self.assertEqual(len(writes),1)
            self.assertEqual(self.srv.assistant.store.reminders(),writes)
            self.expect_fields(TEXT,TIME)
            self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒已设定')&&"
                          "document.querySelector('#reminderReviewPending').hidden","new distinct reminder not confirmed")
            self.expect_fields("", "")  # accepted fresh POST clears body and time together
        first,second=writes
        self.assertNotEqual(first["id"],second["id"])
        self.assertEqual((first["text"],first["due_at"]),(second["text"],second["due_at"]))
        self.assertEqual({r["id"]:r for r in self.api.request(BASE)["reminders"]},{r["id"]:r for r in writes})

    def verify_unchanged_or_retyped_draft(self, retype):
        self.fill(text="核对清单\n准备两份材料")
        writes, reads = [], []
        original = Handler.reply
        def record(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path == ROUTE:
                    self.assertEqual(status, 200); writes.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR); handler.close_connection=True; return
                if handler.command == "GET" and handler.path.startswith(ROUTE+"/"):
                    reads.append(handler.path)
            return original(handler, status, body, html)
        with patch.object(Handler, "reply", record):
            self.click_submit()
            self.b.expect("$('notice').textContent.includes('提醒保存未确认')&&!$('remForm').querySelector('button').disabled",
                          "durable reminder with lost response was not marked uncertain")
            [created] = writes
            self.pending(created)
            if retype:
                # User reconsiders, then independently types a fresh draft that
                # happens to have the same canonical contents as the saved row.
                self.fill("另一条临时草稿", "2099-07-02T12:30")
                self.fill("核对清单\n准备两份材料", TIME)
                self.b.act("$('remText').setSelectionRange(1,4)")
            self.b.act("$('reminderReviewCheck').click()")
            self.b.expect("$('reminderReviewPending').hidden&&$('notice').textContent.includes('已按原编号核对')",
                          "exact readback failed")
            self.expect_fields("核对清单\n准备两份材料" if retype else "", TIME if retype else "")
            if retype:
                self.b.expect("$('remText').selectionStart===1&&$('remText').selectionEnd===4&&"
                              "$('notice').textContent.includes('尚未提交')", "new draft or selected text lost")
        self.assertEqual(reads,[ROUTE+"/"+created["id"]+"/epoch/"+self.srv.assistant._memory_create_epoch])
        self.assertEqual(self.srv.assistant.store.reminders(),[created])
        self.assertEqual(len(writes),1)

    def test_exact_check_clears_entire_untouched_multiline_original(self):
        self.verify_unchanged_or_retyped_draft(False)

    def test_exact_check_preserves_retyped_same_multiline_draft(self):
        self.verify_unchanged_or_retyped_draft(True)

    def test_missing_exact_id_never_reposts_even_with_original_editor(self):
        self.fill();writes=[];reads=[]
        original=AssistantAPI.handle
        def withhold(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path==ROUTE:
                writes.append(dict(payload));raise ValueError("synthetic no create")
            if api is self.srv.assistant and method=="GET" and path.startswith(ROUTE+"/"):
                reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",withhold):
            self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒保存未确认')","missing create did not fail closed")
            [payload]=writes;self.pending({**payload,"id":payload["request_id"]})
            self.b.act("document.querySelector('#reminderReviewCheck').click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实此编号')&&"
                          "!document.querySelector('#reminderReviewCheck').disabled","missing exact read fabricated absence")
            self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原创建编号')",
                          "missing exact ID allowed automatic repeat")
            self.expect_fields(TEXT,TIME)
            self.assertEqual(writes,[payload]);self.assertEqual(reads,[ROUTE+"/"+payload["request_id"]+"/epoch/"+self.srv.assistant._memory_create_epoch])
            self.assertEqual(self.srv.assistant.store.reminders(),[])

    def test_late_exact_receipt_releases_form_and_preserves_new_editor_despite_list_loss(self):
        self.fill();entered,release=Event(),Event();writes=[]
        original=Handler.reply
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE:
                self.assertEqual(status,200);writes.append(body);entered.set()
                if not release.wait(20):raise AssertionError("synthetic create reply not released")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",hold):
            try:
                self.click_submit();self.held(entered)
                [record]=writes;self.pending(record)
                self.fill("Second unrelated draft","2099-06-02T11:30")
                self.pause_list.set();release.set();self.held(self.list_held)
                self.expect_fields("Second unrelated draft","2099-06-02T11:30")
                self.b.expect("document.querySelector('#notice').textContent.includes('提醒已设定')&&"
                              "document.querySelector('#notice').textContent.includes('尚未提交')&&"
                              "!document.querySelector('#remForm button').disabled&&"
                              f"{self.card(record)}?.textContent.includes({json.dumps(record['text'])})",
                              "matching POST receipt depended on unrelated list read")
            finally:
                release.set();self.release_list.set()
            self.b.expect("document.querySelector('#notice').textContent.includes('其他变化暂未核对')",
                          "list outage erased exact receipt")
        self.assertEqual(self.api.request(BASE)["reminders"],writes)


if __name__=="__main__":
    private_display()
    names=("test_lost_create_reload_exact_check_and_terminal_overview_conflicts",
           "test_explicit_abandon_does_not_cancel_and_identical_new_create_is_distinct",
           "test_exact_check_clears_entire_untouched_multiline_original",
           "test_exact_check_preserves_retyped_same_multiline_draft",
           "test_missing_exact_id_never_reposts_even_with_original_editor",
           "test_late_exact_receipt_releases_form_and_preserves_new_editor_despite_list_loss")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(ReminderCreate(n) for n in names)).wasSuccessful())
