"""Real private WebKit/HTTP: a lost cancellation receipt is not a retry signal."""
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import AssistantAPI as Client, BASE
from evidence.browser.check_reminder_create_receipt_webkit import ReminderCreate, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_memory_receipt_deadline_webkit import same_origin_service
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler


CANCEL_KEY="dottttt.reminder-cancel.v1"
CANCEL_KIND="reminder-cancel"


class ReminderCancel(ReminderCreate):
    def cancel_pointer(self,row,epoch):
        item={"kind":CANCEL_KIND,"id":row["id"],"epoch":epoch,"digest":sha256(json.dumps(
            [CANCEL_KIND,epoch,row["id"],row["text"],row["created_at"],row["due_at"]],
            ensure_ascii=False,separators=(",",":")).encode()).hexdigest()}
        raw=f"sessionStorage.getItem({json.dumps(CANCEL_KEY)})"
        self.b.expect(f"!!{raw}&&JSON.parse({raw}).length===1&&"
                      f"Object.keys(JSON.parse({raw})[0]).sort().join(',')==='digest,epoch,id,kind'&&"
                      f"JSON.parse({raw})[0].kind==={json.dumps(item['kind'])}&&"
                      f"JSON.parse({raw})[0].id==={json.dumps(item['id'])}&&"
                      f"JSON.parse({raw})[0].epoch==={json.dumps(item['epoch'])}&&"
                      f"JSON.parse({raw})[0].digest==={json.dumps(item['digest'])}&&"
                      f"!{raw}.includes({json.dumps(row['text'])})&&!{raw}.includes({json.dumps(row['due_at'])})&&"
                      f"!{raw}.includes({json.dumps(row['created_at'])})","not minimal exact cancel pointer")
        return item

    def button(self,row,label):
        return (f"Array.from({self.card(row)}?.querySelectorAll('button')||[])"
                f".find(b=>b.textContent==={json.dumps(label)})")

    def test_lost_committed_cancel_only_exact_read_after_switch_and_stale_list(self):
        rows=[self.api.request(ROUTE,{"text":"合成同名提醒","due_at":f"2099-06-0{day}T10:00:00Z"})
              for day in (1,2)]
        first,second=rows
        thread=self.api.request(BASE+"/threads",{"title":"合成另一个会话"})
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.poll();self.fill("另一条未保存的提醒","2099-06-03T12:30")
        self.b.expect(f"!!{self.button(first,'撤回提醒')}&&!!{self.button(second,'撤回提醒')}","two ordinary distinct plans not ready")
        original_handle,original_reply=AssistantAPI.handle,Handler.reply
        writes,reads=[],[];committed=Event();held_read=Event();release_read=Event()
        held_list=Event();release_list=Event();list_returned=Event()
        wrong=True;hold_old_list=False;dropped=False
        stale=self.api.request(BASE)

        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:writes.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original_handle(api,method,path,payload)
        def fault(handler,status,body,html=False):
            nonlocal dropped
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and status==200 and not dropped:
                    dropped=True;committed.set();handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path==ROUTE+"/"+first["id"]+"/epoch/"+epoch and status==200:
                    if wrong:
                        # Valid genuine different plan, not a spoofed status.
                        sibling=self.srv.assistant.store.reminder_receipt(second["id"])
                        return original_reply(handler,200,sibling,html)
                    held_read.set()
                    if not release_read.wait(20):raise AssertionError("exact read held indefinitely")
                if handler.command=="GET" and handler.path==BASE and hold_old_list and not held_list.is_set():
                    held_list.set()
                    try:
                        if not release_list.wait(20):raise AssertionError("stale list held indefinitely")
                        return original_reply(handler,200,stale,html)
                    finally:list_returned.set()
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",record),patch.object(Handler,"reply",fault):
            try:
                self.drop.set()  # Independent dashboard outage, not SQLite.
                self.b.act(f"window.confirm=()=>true;window.oldCancel={self.button(first,'撤回提醒')};window.oldCancel.focus();window.oldCancel.click()")
                self.held(committed)
                self.b.expect("document.querySelector('#notice').textContent.includes('提醒撤回未确认')","lost committed cancellation was claimed successful")
                current=self.srv.assistant.store.reminders()
                self.assertEqual([r["state"] for r in current],["cancelled","scheduled"])
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
                # Click the ordinary still-visible retry if the old page
                # offered it. Even a captured stale original callback must
                # not send a second POST while the previous receipt is unknown.
                self.b.act(f"{{const retry={self.button(first,'撤回提醒')};if(retry)retry.click();else window.oldCancel.click();}}")
                self.b.spin(.4)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}],"ordinary unknown card sent a second cancellation POST")
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"!!{self.button(second,'撤回提醒')}&&{self.card(first)}.textContent.includes('撤回回执待核对')",
                              "unknown row does not offer exact read only")
                self.expect_fields("另一条未保存的提醒","2099-06-03T12:30")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","different exact-ID response confirmed the wrong plan")
                self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch]);self.assertEqual(len(writes),1)
                # Begin a real stale overview before exact read. After the
                # user switches conversation and moves focus, neither late
                # result may navigate them away or clear their unrelated draft.
                self.drop.clear();wrong=False;hold_old_list=True
                self.b.act("window.cancelLateListDone=false;window.testPoll().then(()=>window.cancelLateListDone=true)")
                self.held(held_list)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.held(held_read)
                self.b.act(f"Array.from(document.querySelectorAll('#threads button')).find(b=>b.dataset.threadId==={json.dumps(thread['id'])}).click()")
                self.b.expect(f"active==={json.dumps(thread['id'])}&&document.querySelector('#chatTitle').textContent==='合成另一个会话'","other conversation did not become current")
                self.b.act("{const p=document.querySelector('#prompt');p.value='另一会话未发送文字';p.dispatchEvent(new Event('input',{bubbles:true}));p.focus();}")
                self.b.expect("document.activeElement.id==='prompt'","current composer not focused")
                release_read.set()
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')", "real exact cancellation read not acknowledged")
                self.cancelled(first)
                release_list.set();self.held(list_returned)
                self.b.expect("window.cancelLateListDone===true", "older list was not released")
                self.cancelled(first)
                self.b.expect(f"active==={json.dumps(thread['id'])}&&document.activeElement.id==='prompt'&&"
                              "document.querySelector('#prompt').value==='另一会话未发送文字'&&"
                              f"!!{self.button(second,'撤回提醒')}","late receipt moved chat, focus, draft or sibling")
                self.expect_fields("另一条未保存的提醒","2099-06-03T12:30")
                self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch]*2)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}])
                self.assertEqual(self.srv.assistant.store.reminders(),current)
                print("ACTUAL_WEBKIT_CANCEL_LOSS committed=1 post=1 wrong_read=1 exact_read=1 old_list_released=1 focus_and_drafts_preserved=1",flush=True)
            finally:release_read.set();release_list.set();self.drop.clear()


    def test_actual_deadline_during_precommit_scheduled_read_never_unlocks_repeat(self):
        first=self.api.request(ROUTE,{"text":"合成慢撤回","due_at":"2099-07-01T10:00:00Z"})
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.poll();self.fill("不应被改动的另一条","2099-06-05T01:30")
        self.b.expect(f"!!{self.button(first,'撤回提醒')}","ordinary cancel not ready")
        original=AssistantAPI.handle
        entered,release,committed=Event(),Event(),Event();writes=[];reads=[]
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:
                    writes.append(dict(payload));entered.set()
                    if not release.wait(30):raise AssertionError("precommit barrier not released")
                    row=original(api,method,path,payload);committed.set();return row
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        # Observe the actual original fetch and AbortSignal; no timer, result,
        # body or signal is replaced and no artificial abort is synthesized.
        self.b.act("""{const fetch=window.fetch.bind(window);window.cancelTiming=[];
          window.fetch=(path,opts)=>{
            if(path!=='/api/assistant/reminders'||opts?.method!=='POST')return fetch(path,opts);
            const start=performance.now(),probe={duration:null,status:null,aborted:false,rejected:false};
            window.cancelTiming.push(probe);
            return fetch(path,opts).then(r=>{probe.duration=performance.now()-start;probe.status=r.status;return r},
              e=>{probe.duration=performance.now()-start;probe.aborted=opts?.signal?.aborted===true;probe.rejected=true;throw e});
          };
        }""")
        with patch.object(AssistantAPI,"handle",handle):
            try:
                self.b.act(f"window.confirm=()=>true;window.precommitCancel={self.button(first,'撤回提醒')};window.precommitCancel.click()")
                self.held(entered)
                self.b.expect(f"!{self.button(first,'撤回提醒')}&&{self.card(first)}.textContent.includes('正在撤回')", "inflight cancellation remained actionable")
                self.b.spin(11)
                self.b.expect("window.cancelTiming.length===1&&window.cancelTiming[0].status===null&&"
                              "window.cancelTiming[0].rejected&&window.cancelTiming[0].aborted&&"
                              "window.cancelTiming[0].duration>=11900&&"
                              "document.querySelector('#notice').textContent.includes('提醒撤回未确认')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","real elapsed deadline failed to restore read-only controls")
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"scheduled")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('本机当前仍显示已计划')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}",
                              "read overtook old write and authorized a retry")
                self.b.act("window.precommitCancel.click()")
                self.b.spin(.15)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch])
                release.set();self.held(committed);self.poll();self.b.spin(.25)
                self.b.expect("window.cancelTiming[0].aborted&&window.cancelTiming[0].status===null&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&{self.card(first)}.textContent.includes('撤回回执待核对')&&"
                              "!document.querySelector('#notice').textContent.includes('已撤回')",
                              "late commitment or list claimed verified cancellation")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')","explicit current read failed")
                self.cancelled(first);self.expect_fields("不应被改动的另一条","2099-06-05T01:30")
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"cancelled")
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch]*2)
                self.b.act("document.title='cancel-elapsed:'+Math.round(window.cancelTiming[0].duration)")
                deadline=monotonic()+2;title=b""
                while monotonic()<deadline and not title.startswith(b"cancel-elapsed:"):
                    self.b.spin(.025);title=self.b._title(self.b.view) or b""
                self.assertTrue(title.startswith(b"cancel-elapsed:"),"actual elapsed witness unavailable")
                elapsed=int(title.split(b":",1)[1])
                print(f"ACTUAL_WEBKIT_CANCEL_TIMEOUT browser_ms={elapsed} scheduled_read_blocked=1 one_post=1 late_commit=1 exact_confirmation=1",flush=True)
            finally:release.set()

    def test_normal_legacy_cancel_ack_and_current_timestamp_without_extra_exact_read(self):
        first=self.api.request(ROUTE,{"text":"  合成旧式提醒  ","due_at":"2099-07-01T10:00:00Z"})
        second=self.api.request(ROUTE,{"text":"另一个计划","due_at":"2099-07-02T10:00:00Z"})
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.poll();self.fill("新提醒草稿","2099-07-03T12:30")
        original=AssistantAPI.handle;writes=[];reads=[]
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:writes.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",record):
            self.b.act(f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.focus();{self.button(first,'撤回提醒')}.click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒已撤回')", "valid legacy POST no longer acknowledged")
            self.cancelled(first);self.poll()
            [current,sibling]=self.srv.assistant.store.reminders()
            self.assertEqual([current['state'],sibling['state']],["cancelled","scheduled"])
            self.assertEqual(current['text'],first['text']);self.assertIsNotNone(current['cancelled_at'])
            self.b.expect(f"state.reminders.find(r=>r.id==={json.dumps(first['id'])}).cancelled_at==={json.dumps(current['cancelled_at'])}&&"
                          f"!!{self.button(second,'撤回提醒')}","normal reconciled timestamp or sibling lost")
            self.b.act(f"window.otherReminderButton={self.button(second,'撤回提醒')};window.otherReminderButton.focus()")
            self.poll()
            self.b.expect(f"document.activeElement===window.otherReminderButton&&{self.button(second,'撤回提醒')}===window.otherReminderButton",
                          "unchanged reminder focus was moved by unrelated list read")
            self.expect_fields("新提醒草稿","2099-07-03T12:30")
            self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
            print("ACTUAL_WEBKIT_CANCEL_NORMAL legacy_exact_ack=1 actual_timestamp=1 sibling_focus_preserved=1",flush=True)


    def test_real_firing_race_reads_terminal_without_claiming_cancellation(self):
        first=self.api.request(ROUTE,{"text":"合成触发竞争","due_at":"2099-07-01T10:00:00Z"})
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.poll();self.fill("另一提醒","2099-07-03T12:30")
        original,original_reply=AssistantAPI.handle,Handler.reply;writes=[];reads=[];statuses=[]
        overview_held,release_overview=Event(),Event()
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:
                    writes.append(dict(payload))
                    # Genuine scheduler transition just ahead of the real
                    # cancellation, not a fabricated fired/cancelled receipt.
                    self.srv.assistant.store.tick("2099-07-01T10:00:01Z")
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE:statuses.append(status)
                # The cancellation failure renders an unknown receipt, then
                # an independent actual overview announces the now-fired
                # alert. Separate those deliveries so a slow DOM observer
                # cannot miss the fleeting global notice. Keep the real
                # scheduler, POST/400 and original browser timer unchanged.
                if (handler.command=="GET" and handler.path==BASE and status==200 and
                        statuses==[400] and not overview_held.is_set()):
                    overview_held.set()
                    if not release_overview.wait(20):raise AssertionError("fired overview not released")
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            try:
                self.b.act(f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click()")
                self.held(overview_held)
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              "document.querySelector('#notice').textContent.includes('提醒撤回未确认')", "firing conflict authorized another cancellation")
                self.assertEqual(statuses,[400]);self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"fired")
                self.cancel_pointer(first,epoch)
                release_overview.set()
                # The stock notification intentionally uses the global
                # notice. It must not erase the separate unknown receipt
                # card, stored digest or allow another cancellation.
                self.b.expect("document.querySelector('#notice').textContent.includes('有新通知')&&"
                              "document.querySelector('#alertPanel').open&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"{self.card(first)}.textContent.includes('撤回回执待核对')", "fired overview displaced the read-only receipt guard")
                self.cancel_pointer(first,epoch)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已经触发，未撤回')&&"
                              f"{self.card(first)}.textContent.includes('已触发')&&!{self.card(first)}.querySelector('button')",
                              "actual fired terminal receipt falsely described cancellation")
                self.expect_fields("另一提醒","2099-07-03T12:30")
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch])
                snapshot=self.api.request(BASE)
                self.assertEqual(snapshot["reminders"][0]["state"],"fired")
                self.assertIsNone(snapshot["reminders"][0]["cancelled_at"])
                self.assertEqual([a["reminder_id"] for a in snapshot["alerts"]],[first["id"]])
                print("ACTUAL_WEBKIT_CANCEL_FIRING_RACE one_post=1 actual_400=1 unknown_then_new_alert=1 pointer_guard=1 exact_fired_read=1 alert_retained=1",flush=True)
            finally:release_overview.set()


    def test_same_tab_reload_after_actual_deadline_preserves_exact_unknown_and_only_reads(self):
        first=self.api.request(ROUTE,{"text":"合成超时重载","due_at":"2099-07-01T10:00:00Z"})
        self.poll();self.fill()
        epoch=self.api.request(BASE)["memory_create_epoch"]
        original=AssistantAPI.handle;writes=[];reads=[]
        entered,release,committed=Event(),Event(),Event()
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:
                    writes.append(dict(payload));entered.set()
                    if not release.wait(30):raise AssertionError("old cancel not released")
                    row=original(api,method,path,payload);committed.set();return row
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        self.b.act("""{const fetch=window.fetch.bind(window);window.cancelReloadWitness={aborted:false,elapsed:null};
          window.fetch=(path,opts)=>{
            if(path!=='/api/assistant/reminders'||opts?.method!=='POST')return fetch(path,opts);
            const start=performance.now();return fetch(path,opts).catch(error=>{
              window.cancelReloadWitness.aborted=opts?.signal?.aborted===true;
              window.cancelReloadWitness.elapsed=performance.now()-start;throw error;});};}
        """)
        with patch.object(AssistantAPI,"handle",record):
            try:
                self.b.act(f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click()")
                self.held(entered);self.b.spin(11)
                self.b.expect("window.cancelReloadWitness.aborted&&window.cancelReloadWitness.elapsed>=11900&&"
                              "document.querySelector('#notice').textContent.includes('提醒撤回未确认')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","actual deadline did not retain current-page uncertainty")
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"scheduled")
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
                # Reload while the sole old request has not reached real
                # cancellation. Its scheduled snapshot cannot unlock repeat.
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                self.b.expect("typeof window.cancelReloadWitness==='undefined'&&state.ready&&"
                              f"state.reminders.some(r=>r.id==={json.dumps(first['id'])}&&r.state==='scheduled')",
                              "same-tab reload did not read actual still-scheduled record")
                self.poll();self.b.spin(.2)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
                # Baseline displayed a new destructive action and actually
                # allowed a second POST. The patched card must be read-only.
                self.b.act(f"{{const retry={self.button(first,'撤回提醒')};if(retry){{window.confirm=()=>true;retry.click();}}}}")
                self.b.spin(.3)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}],"reload exposed a repeat cancellation")
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"{self.card(first)}.textContent.includes('撤回回执待核对')","reload lost pending read-only guard")
                self.cancel_pointer(first,epoch)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('本机当前仍显示已计划')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","still scheduled exact read authorized repeat after reload")
                self.cancel_pointer(first,epoch)
                self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch]);self.assertEqual(len(writes),1)
                release.set();self.held(committed);self.poll()
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","late commit/list improperly cleared unknown pointer")
                self.cancel_pointer(first,epoch)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')&&"
                              f"!sessionStorage.getItem({json.dumps(CANCEL_KEY)})","exact terminal read did not clear durable guard")
                self.cancelled(first)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch]*2)
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"cancelled")
                print("ACTUAL_WEBKIT_CANCEL_RELOAD deadline_aborted=1 digest_pointer=1 automatic_replay=0 scheduled_read_blocked=1 terminal_read=1 one_old_commit=1",flush=True)
            finally:release.set()


    def reload_current(self):
        self.b.act("window.beforeCancelReload=true")
        self.b.expect("window.beforeCancelReload===true","original document marker missing")
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect("typeof window.beforeCancelReload==='undefined'&&state.ready","same-tab document not reloaded")

    def test_storage_write_or_clear_failure_never_replays_and_recovery_only_reads(self):
        first=self.api.request(ROUTE,{"text":"合成存储失败","due_at":"2099-08-01T10:00:00Z"})
        sibling=self.api.request(ROUTE,{"text":"另一条合成提醒","due_at":"2099-08-02T10:00:00Z"})
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.poll();self.fill();writes=[];reads=[];original=AssistantAPI.handle
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE and payload.get("cancel") is True:writes.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",record):
            self.b.act(f"{{const put=Storage.prototype.setItem;Storage.prototype.setItem=function(key,value){{"
                       f"if(key==={json.dumps(CANCEL_KEY)})throw Error('synthetic storage failure');return put.call(this,key,value);}};"
                       f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click();}}")
            self.b.expect("document.querySelector('#notice').textContent.includes('本次未撤回')&&"
                          "document.querySelector('#reminderCancelStorageStatus').textContent.includes('无法可靠保留')&&"
                          f"{self.button(first,'撤回提醒')}?.disabled&&!sessionStorage.getItem({json.dumps(CANCEL_KEY)})",
                          "storage failure did not prevent first POST")
            self.assertEqual(writes,[]);self.assertEqual(reads,[])
            self.assertEqual([r['state'] for r in self.srv.assistant.store.reminders()],["scheduled","scheduled"])
            self.reload_current();self.fill()
            self.b.expect(f"!!{self.button(first,'撤回提醒')}&&!{self.button(first,'撤回提醒')}.disabled","ordinary fresh page did not recover usable storage")
            self.b.act(f"{{const remove=Storage.prototype.removeItem;Storage.prototype.removeItem=function(key){{"
                       f"if(key==={json.dumps(CANCEL_KEY)})throw Error('synthetic clear failure');return remove.call(this,key);}};"
                       f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click();}}")
            self.b.expect("document.querySelector('#notice').textContent.includes('无法可靠清除核对编号')&&"
                          f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","failed pointer clear silently unlocked repeat")
            self.cancel_pointer(first,epoch)
            self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[])
            self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"cancelled")
            self.reload_current()
            self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                          f"!!{self.button(sibling,'撤回提醒')}&&!{self.button(sibling,'撤回提醒')}.disabled","healthy reload lost original marker or blocked unrelated plan")
            self.cancel_pointer(first,epoch)
            self.assertEqual(len(writes),1);self.assertEqual(reads,[])
            self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
            self.b.expect(f"document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')&&!sessionStorage.getItem({json.dumps(CANCEL_KEY)})",
                          "healthy explicit exact read could not clear marker")
            self.cancelled(first)
            self.assertEqual(writes,[{"id":first["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]+"/epoch/"+epoch])
            print("ACTUAL_WEBKIT_CANCEL_STORAGE failed_write_posts=0 failed_clear_guard=1 reload_no_replay=1 explicit_clear=1 sibling_enabled=1",flush=True)

    def test_bounded_map_never_evicts_and_corrupt_storage_fails_closed(self):
        terminal=self.api.request(ROUTE,{"text":"合成达上限的已撤回提醒","due_at":"2099-08-01T10:00:00Z"})
        sibling=self.api.request(ROUTE,{"text":"另一条正常合成提醒","due_at":"2099-08-02T10:00:00Z"})
        third=self.api.request(ROUTE,{"text":"第三条合成提醒","due_at":"2099-08-03T10:00:00Z"})
        self.srv.assistant.store.cancel_reminder(terminal["id"])
        epoch=self.api.request(BASE)["memory_create_epoch"]
        pointer={"kind":CANCEL_KIND,"id":terminal["id"],"epoch":epoch,"digest":sha256(json.dumps(
            [CANCEL_KIND,epoch,terminal["id"],terminal["text"],terminal["created_at"],terminal["due_at"]],
            ensure_ascii=False,separators=(",",":")).encode()).hexdigest()}
        missing=[{"kind":CANCEL_KIND,"id":f"{i:032x}","epoch":epoch,"digest":sha256(str(i).encode()).hexdigest()} for i in range(1,16)]
        items=[pointer,*missing]
        self.poll();self.fill()
        self.b.act(f"sessionStorage.setItem({json.dumps(CANCEL_KEY)},{json.dumps(json.dumps(items,separators=(',',':')))})")
        self.reload_current();original=AssistantAPI.handle;writes=[];reads=[]
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE and payload.get("cancel") is True:writes.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",record):
            self.b.expect("document.querySelector('#reminderCancelStorageStatus').textContent.includes('已达上限')&&"
                          f"{self.button(sibling,'撤回提醒')}?.disabled&&!!{self.button(terminal,'仅核对撤回状态')}&&"
                          f"document.querySelectorAll('#reminders button').length===18", "bounded markers were evicted or another write enabled")
            # No automatic exact reads of the 15 missing synthetic IDs.
            self.b.act(f"window.confirm=()=>true;cancelReminder(state.reminders.find(r=>r.id==={json.dumps(sibling['id'])}),state.memory_create_epoch,reminderGeneration)")
            self.b.spin(.15)
            self.assertEqual(writes,[]);self.assertEqual(reads,[])
            self.b.act(f"{self.button(terminal,'仅核对撤回状态')}.click()")
            raw=f"sessionStorage.getItem({json.dumps(CANCEL_KEY)})";remaining=json.dumps(missing,separators=(',',':'))
            self.b.expect(f"!!{raw}&&JSON.stringify(JSON.parse({raw}))==={json.dumps(remaining)}&&"
                          f"!!{self.button(sibling,'撤回提醒')}&&!{self.button(sibling,'撤回提醒')}.disabled",
                          "verified only one terminal marker did not release one slot")
            self.b.act(f"window.confirm=()=>true;{self.button(sibling,'撤回提醒')}.click()")
            self.b.expect(f"document.querySelector('#notice').textContent.includes('提醒已撤回')&&JSON.stringify(JSON.parse({raw}))==={json.dumps(remaining)}",
                          "unrelated cancel did not retain all 15 old markers")
            self.cancelled(sibling)
            self.assertEqual(writes,[{"id":sibling["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+terminal["id"]+"/epoch/"+epoch])
            # Corruption is never silently discarded or replaced to write.
            broken=json.dumps(items+[missing[0]],separators=(',',':'))
            self.b.act(f"sessionStorage.setItem({json.dumps(CANCEL_KEY)},{json.dumps(broken)})")
            self.reload_current()
            self.b.expect("document.querySelector('#reminderCancelStorageStatus').textContent.includes('无法可靠保留')&&"
                          f"{self.button(third,'撤回提醒')}?.disabled&&{raw}==={json.dumps(broken)}","oversized/duplicate pointer storage was overwritten")
            self.b.act(f"window.confirm=()=>true;cancelReminder(state.reminders.find(r=>r.id==={json.dumps(third['id'])}),state.memory_create_epoch,reminderGeneration)")
            self.b.spin(.15)
            self.assertEqual(writes,[{"id":sibling["id"],"cancel":True,"epoch":epoch}]);self.assertEqual(reads,[ROUTE+"/"+terminal["id"]+"/epoch/"+epoch])
            self.assertEqual(self.srv.assistant.store.reminders()[2]["state"],"scheduled")
            print("ACTUAL_WEBKIT_CANCEL_BOUNDED capacity=16 no_eviction=1 unrelated_after_slot=1 corrupt_no_write=1",flush=True)


    def test_epoch_change_during_digest_and_exact_read_never_grants_or_clears(self):
        row=self.api.request(ROUTE,{"text":"合成epoch竞态","due_at":"2099-09-01T10:00:00Z"})
        self.poll();self.fill();original_handle,original_reply=AssistantAPI.handle,Handler.reply
        writes=[];reads=[];dropped=Event();entered=Event();release=Event();hold_read=True
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE and payload.get("cancel") is True:writes.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append((api._memory_create_epoch,path))
            return original_handle(api,method,path,payload)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and status==200:
                    dropped.set();handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/"+row["id"]+"/epoch/") and status==200 and hold_read:
                    entered.set()
                    if not release.wait(20):raise AssertionError("old exact read not released")
            return original_reply(handler,status,body,html)
        def rotate():
            old=self.srv.assistant;self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
            epoch=self.api.request(BASE)["memory_create_epoch"];self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(epoch)}","new service epoch not observed")
            return epoch
        with patch.object(AssistantAPI,"handle",record),patch.object(Handler,"reply",hold):
            try:
                self.b.act("""{const original=crypto.subtle.digest.bind(crypto.subtle);window.releaseCancelDigest=null;
                 crypto.subtle.digest=(...args)=>new Promise(resolve=>window.releaseCancelDigest=()=>{
                    crypto.subtle.digest=original;original(...args).then(resolve);});}""")
                self.b.act(f"window.confirm=()=>true;{self.button(row,'撤回提醒')}.click()")
                self.b.expect("typeof window.releaseCancelDigest==='function'","real hash before POST not held")
                first_epoch=rotate();self.b.act("window.releaseCancelDigest()")
                self.b.expect("document.querySelector('#notice').textContent.includes('未发出撤回请求')&&"
                              f"!!{self.button(row,'撤回提醒')}&&!sessionStorage.getItem({json.dumps(CANCEL_KEY)})","stale pre-hash authority dispatched")
                self.assertEqual(writes,[]);self.assertEqual(reads,[])
                self.b.act(f"{self.button(row,'撤回提醒')}.click()")
                self.held(dropped)
                self.b.expect(f"!!{self.button(row,'仅核对撤回状态')}","new explicit cancellation loss not guarded")
                self.cancel_pointer(row,first_epoch)
                self.b.act(f"{self.button(row,'仅核对撤回状态')}.click()")
                self.held(entered);second_epoch=rotate();self.assertNotEqual(first_epoch,second_epoch)
                hold_read=False;release.set()
                self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实')&&"
                              f"!!{self.button(row,'仅核对撤回状态')}","late old-epoch exact read incorrectly cleared marker")
                self.cancel_pointer(row,first_epoch)
                self.b.act(f"{self.button(row,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('原核对编号仍保留')&&"
                              f"!!{self.button(row,'仅核对撤回状态')}&&!{self.button(row,'撤回提醒')}","new epoch terminal rearmed old pointer")
                self.cancel_pointer(row,first_epoch)
                self.assertEqual(writes,[{"id":row["id"],"cancel":True,"epoch":first_epoch}]);self.assertEqual(reads,[(first_epoch,ROUTE+"/"+row["id"]+"/epoch/"+first_epoch),(second_epoch,ROUTE+"/"+row["id"]+"/epoch/"+second_epoch)])
                print("ACTUAL_WEBKIT_CANCEL_EPOCH digest_old_no_post=1 late_read_no_clear=1 new_terminal_read_only=1",flush=True)
            finally:release.set()


class ReminderCancelCold(ReminderCancel):
    def setUp(self):
        # Real browser tab outlives four actual service/SQLite lifetimes on
        # the same port; no fake workspace IDs, no patched digest or API URL.
        stack=self.enterContext(ExitStack());self.folder=Path(stack.enter_context(TemporaryDirectory()))
        cert=self.folder/"leaf.pem"
        subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=Disposable Cancel Cold","-keyout",str(self.folder/"key"),"-out",str(cert)],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
        self.b=Browser(stack,cert)

    def open_epoch(self,url,epoch):
        self.b.navigate(url)
        self.b.expect(f"state.ready&&state.memory_create_epoch==={json.dumps(epoch)}","new real service epoch not ready")

    def close_page(self):
        self.b.navigate("about:blank");self.b.expect("location.href==='about:blank'","old page did not leave")

    def poll(self):
        self.b.act("window.coldPollDone=false;refresh().then(()=>window.coldPollDone=true)")
        self.b.expect("window.coldPollDone===true","real overview not completed")

    def test_cold_same_origin_different_workspace_missing_and_wrong_digest_only_exact_current_terminal(self):
        db=self.folder/"original.sqlite";foreign_db=self.folder/"foreign.sqlite";clone_db=self.folder/"clone.sqlite"
        services=[];writes=[];reads=[];entered,release,abandoned=Event(),Event(),Event();original=AssistantAPI.handle
        def handle(api,method,path,payload=None):
            if any(api is app.assistant for app in services):
                if method=="POST" and path==ROUTE and payload.get("cancel") is True:
                    writes.append((api._memory_create_epoch,dict(payload)))
                    if api is services[0].assistant:
                        entered.set()
                        if not release.wait(30):raise AssertionError("old precommit barrier not released")
                        abandoned.set();raise ValueError("synthetic first service abandoned before commit")
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append((api._memory_create_epoch,path))
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            with same_origin_service(db,0) as first_host:
                services.append(first_host);port=first_host.server_port;url=f"http://127.0.0.1:{port}/assistant";client=Client(port)
                first=client.request(ROUTE,{"text":"  合成原工作区提醒  ","due_at":"2099-08-01T10:00:00Z"})
                epoch=client.request(BASE)["memory_create_epoch"]
                self.open_epoch(url,epoch);self.fill()
                self.b.act("""{const fetch=window.fetch.bind(window);window.cancelColdAbort={aborted:false,elapsed:null};
                  window.fetch=(path,opts)=>{
                    if(path!=='/api/assistant/reminders'||opts?.method!=='POST')return fetch(path,opts);
                    const start=performance.now();return fetch(path,opts).catch(error=>{
                      window.cancelColdAbort.aborted=opts?.signal?.aborted===true;
                      window.cancelColdAbort.elapsed=performance.now()-start;throw error;});};}
                """)
                try:
                    self.b.act(f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click()")
                    self.held(entered);self.b.spin(11)
                    self.b.expect("window.cancelColdAbort.aborted&&window.cancelColdAbort.elapsed>=11900&&"
                                  f"!!{self.button(first,'仅核对撤回状态')}","first real service deadline did not keep unknown")
                    self.cancel_pointer(first,epoch)
                    self.assertEqual(first_host.assistant.store.reminders()[0]["state"],"scheduled")
                    release.set();self.held(abandoned);self.close_page()
                finally:release.set()
            self.assertEqual(first_host.socket.fileno(),-1)
            with self.assertRaises(sqlite3.ProgrammingError):first_host.assistant.store.reminders()
            self.assertEqual(writes,[(epoch,{"id":first["id"],"cancel":True,"epoch":epoch})]);self.assertEqual(reads,[])
            # New actual workspace at identical origin. Missing ID and same
            # ID/different original bytes both fail closed; no browser replay.
            with same_origin_service(foreign_db,port) as foreign:
                services.append(foreign);client=Client(port)
                sibling=client.request(ROUTE,{"text":"另一工作区独立提醒","due_at":"2099-08-03T10:00:00Z"})
                foreign_epoch=client.request(BASE)["memory_create_epoch"];self.assertNotEqual(foreign_epoch,epoch)
                self.open_epoch(url,foreign_epoch)
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"{self.card(first)}.textContent.includes('本机服务已经变化')&&"
                              f"!{self.card(first)}.textContent.includes({json.dumps(first['text'])})&&"
                              f"!!{self.button(sibling,'撤回提醒')}&&!{self.button(sibling,'撤回提醒')}.disabled","missing original pointer leaked text or armed a write")
                self.cancel_pointer(first,epoch)
                self.assertEqual(reads,[]);self.assertEqual(len(writes),1)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","missing ID unlocked or confirmed prior cancellation")
                self.assertEqual(reads,[(foreign_epoch,ROUTE+"/"+first["id"]+"/epoch/"+foreign_epoch)])
                client.request(ROUTE,{"request_id":first["id"],"text":"同编号不同正文的合成记录","due_at":"2099-08-04T10:00:00Z"})
                self.poll();self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","same ID, different workspace body incorrectly confirmed")
                self.cancel_pointer(first,epoch)
                self.assertEqual(reads,[(foreign_epoch,ROUTE+"/"+first["id"]+"/epoch/"+foreign_epoch)]*2);self.assertEqual(len(writes),1)
                # An unrelated fresh user choice remains possible and clears
                # only its own pointer, not the old ambiguous workspace ID.
                self.b.act(f"window.confirm=()=>true;{self.button(sibling,'撤回提醒')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('提醒已撤回')","unrelated current-workspace cancellation blocked")
                self.cancelled(sibling);self.cancel_pointer(first,epoch)
                self.assertEqual(writes,[(epoch,{"id":first["id"],"cancel":True,"epoch":epoch}),(foreign_epoch,{"id":sibling["id"],"cancel":True,"epoch":foreign_epoch})])
                self.assertEqual({r['id']:r['state'] for r in foreign.assistant.store.reminders()},
                                 {sibling['id']:"cancelled",first['id']:"scheduled"})
                self.close_page()
            self.assertEqual(foreign.socket.fileno(),-1)
            # Copy only the closed synthetic original DB into a genuine new
            # workspace with identical immutable row bytes. A terminal read
            # of that clone must not remove the original pending pointer.
            with sqlite3.connect(db) as src, sqlite3.connect(clone_db) as dst:
                src.backup(dst)
            src.close();dst.close()
            with same_origin_service(clone_db,port) as clone:
                services.append(clone);client=Client(port);clone_epoch=client.request(BASE)["memory_create_epoch"]
                self.assertNotIn(clone_epoch,(epoch,foreign_epoch))
                clone.assistant.store.cancel_reminder(first["id"])
                self.open_epoch(url,clone_epoch);self.cancel_pointer(first,epoch)
                self.assertEqual(len(writes),2);self.assertEqual(len(reads),2)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')&&"
                              "document.querySelector('#notice').textContent.includes('不能推断原工作区')&&"
                              "document.querySelector('#notice').textContent.includes('原核对编号仍保留')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","identical clone terminal rearmed original workspace")
                self.cancel_pointer(first,epoch);self.close_page()
                self.assertEqual(reads,[(foreign_epoch,ROUTE+"/"+first["id"]+"/epoch/"+foreign_epoch)]*2+[(clone_epoch,ROUTE+"/"+first["id"]+"/epoch/"+clone_epoch)])
            self.assertEqual(clone.socket.fileno(),-1)
            with same_origin_service(db,port) as reopened:
                services.append(reopened);client=Client(port);current_epoch=client.request(BASE)["memory_create_epoch"]
                self.assertNotIn(current_epoch,(epoch,foreign_epoch,clone_epoch));self.open_epoch(url,current_epoch)
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"{self.card(first)}.textContent.includes('本机服务已经变化')","cold original service rearmed cancellation")
                self.cancel_pointer(first,epoch)
                self.assertEqual(len(writes),2);self.assertEqual(len(reads),3)
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('本机当前仍显示已计划')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","old-epoch scheduled exact row unlocked repeat")
                self.cancel_pointer(first,epoch)
                self.assertEqual(reopened.assistant.store.reminders()[0]["state"],"scheduled")
                # Independent synthetic owner changes this exact record. The
                # original browser request never committed or was replayed.
                reopened.assistant.store.cancel_reminder(first["id"]);self.poll()
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}","current overview silently cleared pending old pointer")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')&&"
                              "document.querySelector('#notice').textContent.includes('不能推断原工作区')&&"
                              "document.querySelector('#notice').textContent.includes('原核对编号仍保留')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}","old-epoch exact terminal overclaimed or cleared original lock")
                self.cancel_pointer(first,epoch)
                self.assertEqual(writes,[(epoch,{"id":first["id"],"cancel":True,"epoch":epoch}),(foreign_epoch,{"id":sibling["id"],"cancel":True,"epoch":foreign_epoch})])
                self.assertEqual(reads,[(foreign_epoch,ROUTE+"/"+first["id"]+"/epoch/"+foreign_epoch)]*2+[(clone_epoch,ROUTE+"/"+first["id"]+"/epoch/"+clone_epoch)]+[(current_epoch,ROUTE+"/"+first["id"]+"/epoch/"+current_epoch)]*2)
                self.assertEqual(reopened.assistant.store.reminders()[0]["state"],"cancelled")
        print("ACTUAL_WEBKIT_CANCEL_COLD lifetimes=4 same_origin=1 missing=1 collision=1 identical_clone_no_clear=1 original_post=1 unrelated_post=1 explicit_reads=5 current_terminal_only=1",flush=True)


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(ReminderCancel(name) for name in (
        "test_lost_committed_cancel_only_exact_read_after_switch_and_stale_list",
        "test_actual_deadline_during_precommit_scheduled_read_never_unlocks_repeat",
        "test_normal_legacy_cancel_ack_and_current_timestamp_without_extra_exact_read",
        "test_real_firing_race_reads_terminal_without_claiming_cancellation",
        "test_same_tab_reload_after_actual_deadline_preserves_exact_unknown_and_only_reads",
        "test_storage_write_or_clear_failure_never_replays_and_recovery_only_reads",
        "test_bounded_map_never_evicts_and_corrupt_storage_fails_closed",
        "test_epoch_change_during_digest_and_exact_read_never_grants_or_clears"))
    suite.addTest(ReminderCancelCold("test_cold_same_origin_different_workspace_missing_and_wrong_digest_only_exact_current_terminal"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
