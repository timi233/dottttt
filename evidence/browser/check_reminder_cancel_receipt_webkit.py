"""Real private WebKit/HTTP: a lost cancellation receipt is not a retry signal."""
import json
import socket
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.check_reminder_create_receipt_webkit import ReminderCreate, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ReminderCancel(ReminderCreate):
    def button(self,row,label):
        return (f"Array.from({self.card(row)}?.querySelectorAll('button')||[])"
                f".find(b=>b.textContent==={json.dumps(label)})")

    def test_lost_committed_cancel_only_exact_read_after_switch_and_stale_list(self):
        rows=[self.api.request(ROUTE,{"text":"合成同名提醒","due_at":f"2099-06-0{day}T10:00:00Z"})
              for day in (1,2)]
        first,second=rows
        thread=self.api.request(BASE+"/threads",{"title":"合成另一个会话"})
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
                if handler.command=="GET" and handler.path==ROUTE+"/"+first["id"] and status==200:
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
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[])
                # Click the ordinary still-visible retry if the old page
                # offered it. Even a captured stale original callback must
                # not send a second POST while the previous receipt is unknown.
                self.b.act(f"{{const retry={self.button(first,'撤回提醒')};if(retry)retry.click();else window.oldCancel.click();}}")
                self.b.spin(.4)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}],"ordinary unknown card sent a second cancellation POST")
                self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                              f"!!{self.button(second,'撤回提醒')}&&{self.card(first)}.textContent.includes('撤回回执待核对')",
                              "unknown row does not offer exact read only")
                self.expect_fields("另一条未保存的提醒","2099-06-03T12:30")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('仍未核实')&&"
                              f"!!{self.button(first,'仅核对撤回状态')}","different exact-ID response confirmed the wrong plan")
                self.assertEqual(reads,[ROUTE+"/"+first["id"]]);self.assertEqual(len(writes),1)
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
                self.assertEqual(reads,[ROUTE+"/"+first["id"]]*2)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}])
                self.assertEqual(self.srv.assistant.store.reminders(),current)
                print("ACTUAL_WEBKIT_CANCEL_LOSS committed=1 post=1 wrong_read=1 exact_read=1 old_list_released=1 focus_and_drafts_preserved=1",flush=True)
            finally:release_read.set();release_list.set();self.drop.clear()


    def test_actual_deadline_during_precommit_scheduled_read_never_unlocks_repeat(self):
        first=self.api.request(ROUTE,{"text":"合成慢撤回","due_at":"2099-07-01T10:00:00Z"})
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
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]])
                release.set();self.held(committed);self.poll();self.b.spin(.25)
                self.b.expect("window.cancelTiming[0].aborted&&window.cancelTiming[0].status===null&&"
                              f"!!{self.button(first,'仅核对撤回状态')}&&{self.card(first)}.textContent.includes('撤回回执待核对')&&"
                              "!document.querySelector('#notice').textContent.includes('已撤回')",
                              "late commitment or list claimed verified cancellation")
                self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
                self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已撤回')","explicit current read failed")
                self.cancelled(first);self.expect_fields("不应被改动的另一条","2099-06-05T01:30")
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"cancelled")
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]]*2)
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
            self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[])
            print("ACTUAL_WEBKIT_CANCEL_NORMAL legacy_exact_ack=1 actual_timestamp=1 sibling_focus_preserved=1",flush=True)


    def test_real_firing_race_reads_terminal_without_claiming_cancellation(self):
        first=self.api.request(ROUTE,{"text":"合成触发竞争","due_at":"2099-07-01T10:00:00Z"})
        self.poll();self.fill("另一提醒","2099-07-03T12:30")
        original=AssistantAPI.handle;writes=[];reads=[]
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ROUTE:
                    writes.append(dict(payload))
                    # Genuine scheduler transition just ahead of the real
                    # cancellation, not a fabricated fired/cancelled receipt.
                    self.srv.assistant.store.tick("2099-07-01T10:00:01Z")
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            self.b.act(f"window.confirm=()=>true;{self.button(first,'撤回提醒')}.click()")
            self.b.expect(f"!!{self.button(first,'仅核对撤回状态')}&&!{self.button(first,'撤回提醒')}&&"
                          "document.querySelector('#notice').textContent.includes('提醒撤回未确认')", "firing conflict authorized another cancellation")
            self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"fired")
            self.b.act(f"{self.button(first,'仅核对撤回状态')}.click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('已核对：提醒已经触发，未撤回')&&"
                          f"{self.card(first)}.textContent.includes('已触发')&&!{self.card(first)}.querySelector('button')",
                          "actual fired terminal receipt falsely described cancellation")
            self.expect_fields("另一提醒","2099-07-03T12:30")
            self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[ROUTE+"/"+first["id"]])
            snapshot=self.api.request(BASE)
            self.assertEqual(snapshot["reminders"][0]["state"],"fired")
            self.assertIsNone(snapshot["reminders"][0]["cancelled_at"])
            self.assertEqual([a["reminder_id"] for a in snapshot["alerts"]],[first["id"]])
            print("ACTUAL_WEBKIT_CANCEL_FIRING_RACE one_post=1 exact_fired_read=1 alert_retained=1",flush=True)


    def test_same_tab_reload_after_actual_deadline_never_automatically_replays(self):
        first=self.api.request(ROUTE,{"text":"合成超时重载","due_at":"2099-07-01T10:00:00Z"})
        self.poll();self.fill()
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
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[])
                # Deliberate reload while the old request still has not
                # reached the real cancellation. The current list is truthful
                # but must not be treated as proof that the prior request
                # cannot still commit. No cancellation pointer is persisted.
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                self.b.expect("typeof window.cancelReloadWitness==='undefined'&&state.ready&&"
                              f"!!{self.button(first,'撤回提醒')}&&!{self.button(first,'仅核对撤回状态')}&&"
                              f"{self.card(first)}.textContent.includes('已计划')","same-tab post-deadline reload did not show actual current list")
                self.poll();self.b.spin(.3)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[])
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"scheduled")
                # No fresh confirmation or new POST. The sole old request
                # finally commits, and the normal read reflects durable state.
                release.set();self.held(committed);self.poll();self.cancelled(first)
                self.assertEqual(writes,[{"id":first["id"],"cancel":True}]);self.assertEqual(reads,[])
                self.assertEqual(self.srv.assistant.store.reminders()[0]["state"],"cancelled")
                print("ACTUAL_WEBKIT_CANCEL_RELOAD deadline_aborted=1 pointer_current_page_only=1 automatic_replay=0 one_old_commit=1",flush=True)
            finally:release.set()


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(ReminderCancel(name) for name in (
        "test_lost_committed_cancel_only_exact_read_after_switch_and_stale_list",
        "test_actual_deadline_during_precommit_scheduled_read_never_unlocks_repeat",
        "test_normal_legacy_cancel_ack_and_current_timestamp_without_extra_exact_read",
        "test_real_firing_race_reads_terminal_without_claiming_cancellation",
        "test_same_tab_reload_after_actual_deadline_never_automatically_replays"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
