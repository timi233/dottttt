"""Ordinary private WebKitGTK + loopback/SQLite one-shot memory creation."""
from hashlib import sha256
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_create_id, memory_match
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler

ROUTE=BASE+"/memory"
ONCE=ROUTE+"/once"
KEY="dottttt.review-create.memory.v1"
TEXT="  合成普通记忆｜原正文  "
EDIT="该记录已由另一端修改"
KEEP="记忆[来信称呼]：合成称呼"


class MemoryCreate(DashboardPollWebKit):
    def fill(self,text=TEXT):
        self.b.act("document.querySelector('#memPanel').open=true")
        self.b.act(f"{{const f=document.querySelector('#memText');f.value={json.dumps(text)};"
                   "f.dispatchEvent(new Event('input',{bubbles:true}));}")
    def fields(self,text):
        self.b.expect(f"document.querySelector('#memText').value==={json.dumps(text)}","memory editor text changed")
    def submit(self):
        self.b.act("document.querySelector('#memForm button').click()")
    def check(self):
        self.b.act("document.querySelector('#memoryReviewCheck').click()")
    def poll(self):
        self.b.act("window.memPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.memPollDone=true)")
        self.b.expect("window.memPollDone===true","ordinary overview did not finish")
    def card(self,row):
        return f"document.querySelector('#memory li[data-memory-id={json.dumps(row['id'])}]')"
    def pointer(self,payload,row):
        raw=f"sessionStorage.getItem({json.dumps(KEY)})"
        digest=sha256(json.dumps(["memory",payload["creation_epoch"],row["id"],row["text"]],
                                 ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
        self.assertEqual(row["id"],memory_create_id(payload["creation_epoch"],payload["request_id"]))
        self.b.expect(f"!!{raw}&&Object.keys(JSON.parse({raw})).sort().join(',')==='digest,epoch,id,kind'&&"
                      f"JSON.parse({raw}).id==={json.dumps(row['id'])}&&JSON.parse({raw}).kind==='memory'&&"
                      f"JSON.parse({raw}).epoch==={json.dumps(payload['creation_epoch'])}&&"
                      f"JSON.parse({raw}).digest==={json.dumps(digest)}&&!{raw}.includes({json.dumps(payload['request_id'])})&&"
                      f"!{raw}.includes({json.dumps(row['text'])})&&!document.querySelector('#memoryReviewPending').hidden",
                      "not the minimal epoch/derived-id/digest pointer")
    def pending_card(self,row,shown=None):
        card=self.card(row)
        self.b.expect(f"{card}?.textContent.includes({json.dumps(shown if shown is not None else row['text'])})&&"
                      f"{card}.textContent.includes('保存回执待核对')&&!{card}.querySelector('button')",
                      "actual current pending row hidden or exposed mutation controls")
    def forget(self):
        self.b.act("window.confirm=q=>true;document.querySelector('#memoryReviewForget').click()")
        self.b.expect("document.querySelector('#memoryReviewPending').hidden&&"
                      "document.querySelector('#notice').textContent.includes('没有删除或重新保存')",
                      "explicit stop changed data or kept pointer")

    def test_lost_same_tab_current_edit_exact_mismatch_explicit_stop_then_delete(self):
        sibling=self.api.request(ROUTE,{"text":TEXT.strip()})
        tagged=self.api.request(ROUTE,{"text":KEEP})
        self.poll();self.fill()
        bodies,writes,reads,ordinary=[],[],[],[];bad_memory=None
        original_handle=AssistantAPI.handle;original_reply=Handler.reply
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST":
                if path==ONCE:bodies.append(dict(payload))
                elif path==ROUTE and "lookup" not in payload:ordinary.append(dict(payload))
            if api is self.srv.assistant and method=="GET" and path.startswith(ROUTE+"/"):
                reads.append(path)
            return original_handle(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body)
                if len(writes)==1:
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            if handler.server is self.srv and handler.command=="GET" and handler.path==BASE and status==200:
                if bad_memory=="missing":
                    body={k:v for k,v in body.items() if k!="memory"}
                elif bad_memory=="null":
                    body={**body,"memory":None}
                elif bad_memory=="duplicate":
                    body={**body,"memory":[writes[0],writes[0]]}
                elif bad_memory=="invalid":
                    body={**body,"memory":[{"id":"bogus","text":"invalid fixture","created_at":"not a time"}]}
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆保存未确认')&&"
                          "!document.querySelector('#memForm button').disabled","lost create not flagged")
            [row]=writes;[payload]=bodies
            self.assertEqual(set(payload),{"text","request_id","creation_epoch"})
            self.pointer(payload,row);self.fields(TEXT);self.poll();self.pending_card(row)
            sibling_card=self.card(sibling)
            self.b.expect(f"{sibling_card}?.querySelectorAll('button').length===2","same-text sibling actions blocked")
            for bad_memory in ("missing","null","duplicate","invalid"):
                self.poll();self.pending_card(row)
                self.b.expect(f"{sibling_card}?.querySelectorAll('button').length===2","malformed overview hid live sibling")
            bad_memory=None
            # The private memory lookup can still use its current actual saved row.
            self.b.act("document.querySelector('#memLookupLabel').value='来信称呼';"
                       "document.querySelector('#memLookupRun').click()")
            self.b.expect("document.querySelector('#memLookupValue').textContent==='合成称呼'","ordinary saved lookup broken")
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("window.testPoll&&document.querySelector('#send:not(:disabled)')&&"
                          "document.querySelector('#memPanel').open","same-tab pointer did not restore")
            self.pointer(payload,row);self.fields("");self.pending_card(row)
            self.assertEqual((len(bodies),len(reads)),(1,0))
            self.fill();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原记忆编号')",
                          "same-tab repeat allowed create")
            self.api.request(ROUTE,{"id":row["id"],"text":EDIT,"if_match":memory_match(row["id"],row["text"])})
            self.poll();self.pending_card(row,EDIT)
            self.check()
            self.b.expect("document.querySelector('#notice').textContent.includes('摘要不匹配')&&"
                          "!document.querySelector('#memoryReviewCheck').disabled","edited current record matched old digest")
            self.pointer(payload,row);self.pending_card(row,EDIT)
            self.b.act("window.confirm=q=>false;document.querySelector('#memoryReviewForget').click()")
            self.pointer(payload,row)
            self.forget()
            card=self.card(row)
            self.b.expect(f"{card}?.textContent.includes({json.dumps(EDIT)})&&{card}.querySelectorAll('button').length===2",
                          "explicit stop did not restore current row editing")
            self.b.act(f"window.confirm=q=>true;Array.from({card}.querySelectorAll('button')).find(b=>b.textContent==='删除记忆').click()")
            self.b.expect(f"!{card}","explicit ordinary deletion did not remove current memory")
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆已删除')","delete not acknowledged")
            self.assertEqual(len(bodies),1);self.assertEqual(reads,[ROUTE+"/"+row["id"]])
            self.assertEqual(ordinary,[{"id":row["id"],"text":EDIT,"if_match":memory_match(row["id"],row["text"])},
                                       {"id":row["id"],"delete":True,"if_match":memory_match(row["id"],EDIT),
                                        "epoch":self.srv.assistant._memory_create_epoch}])
            # A deliberate fresh create may save identical text, but it
            # gets a different derived ID and cannot resurrect the deleted ID.
            self.fill();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆已保存')&&"
                          "document.querySelector('#memoryReviewPending').hidden","fresh explicit identical save did not finish")
        new=writes[1];self.assertNotEqual(new["id"],row["id"])
        self.assertEqual(new["id"],memory_create_id(bodies[1]["creation_epoch"],bodies[1]["request_id"]))
        self.assertEqual({r["id"]:r for r in self.srv.assistant.store.memory()},
                         {r["id"]:r for r in (new,sibling,tagged)})

    def test_late_post_after_edit_and_late_read_after_delete_never_restore(self):
        self.fill();entered,release=Event(),Event();read_entered,read_release=Event(),Event();writes=[];reads=[]
        original=Handler.reply;stale=False
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body);entered.set()
                if not release.wait(20):raise AssertionError("create reply not released")
            if handler.server is self.srv and handler.command=="GET" and handler.path.startswith(ROUTE+"/") and status==200:
                reads.append(handler.path);read_entered.set()
                if not read_release.wait(20):raise AssertionError("exact read not released")
            if handler.server is self.srv and handler.command=="GET" and handler.path==BASE and stale:
                body={**body,"memory":[writes[0]]}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.submit();self.held(entered);[row]=writes
                # Edit after real commit while the browser's response is held.
                self.api.request(ROUTE,{"id":row["id"],"text":EDIT,"if_match":memory_match(row["id"],row["text"])})
                self.poll();self.pending_card(row,EDIT)
                release.set()
                self.b.expect("document.querySelector('#notice').textContent.includes('当前列表可能已变更或删除')&&"
                              "!document.querySelector('#memoryReviewCheck').disabled","old POST receipt restored edited note")
                self.pending_card(row,EDIT);self.fields(TEXT)
                # Owner deliberately restores original wording, then the
                # exact current read returns that real note but arrives late.
                self.api.request(ROUTE,{"id":row["id"],"text":row["text"],"if_match":memory_match(row["id"],EDIT)})
                self.poll();self.pending_card(row)
                self.check();self.held(read_entered)
                self.api.request(ROUTE,{"id":row["id"],"delete":True,"if_match":memory_match(row["id"],row["text"])})
                self.poll()
                self.b.expect(f"!{self.card(row)}","current overview did not remove deleted memory")
                # Even if a subsequent stale list looks like the old valid
                # note again, a witnessed change/deletion cannot be undone
                # by this in-flight older exact reply.
                stale=True;self.poll();self.pending_card(row)
                read_release.set()
                self.b.expect("document.querySelector('#notice').textContent.includes('当前列表可能已变更或删除')&&"
                              "!document.querySelector('#memoryReviewPending').hidden&&"
                              "!document.querySelector('#memoryReviewCheck').disabled","old exact read resurrected deleted note")
                self.pending_card(row)
                stale=False;self.poll()
                self.b.expect(f"!{self.card(row)}","fresh overview could not remove stale displayed row")
                self.fields(TEXT)
            finally:release.set();read_release.set()
        self.assertEqual(len(writes),1);self.assertEqual(reads,[ROUTE+"/"+row["id"]])
        self.assertEqual(self.srv.assistant.store.memory(),[])

    def test_old_pointer_after_actual_api_epoch_rotation_cannot_create_or_replay(self):
        self.fill();creates=[];writes=[];reads=[]
        original_handle=AssistantAPI.handle;original_reply=Handler.reply
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ONCE:creates.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original_handle(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body);handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆保存未确认')","lost create not flagged")
            [row]=writes;[payload]=creates;self.pointer(payload,row)
            self.api.request(ROUTE,{"id":row["id"],"delete":True,"if_match":memory_match(row["id"],row["text"])})
            # Genuine new service API instance + new random epoch on the
            # same stored DB/loopback origin. No fake epoch response or model.
            old=self.srv.assistant
            self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
            new_epoch=self.api.request(BASE)["memory_create_epoch"]
            self.assertNotEqual(new_epoch,payload["creation_epoch"])
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect(f"state.memory_create_epoch==={json.dumps(new_epoch)}&&"
                          "document.querySelector('#memoryReviewStatus').textContent.includes('本机服务已经变化')",
                          "new actual API epoch not distinguished from old pointer")
            self.pointer(payload,row);self.fields("")
            self.assertEqual(reads,[])
            self.fill();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原记忆编号')","old epoch repeated POST")
            self.check()
            self.b.expect("document.querySelector('#notice').textContent.includes('尚不能核实原记忆是否仍存在')&&"
                          "!document.querySelector('#memoryReviewCheck').disabled","missing original reported as saved")
            self.pointer(payload,row);self.assertEqual(creates,[payload]);self.assertEqual(reads,[ROUTE+"/"+row["id"]])
            self.forget()
        self.assertEqual(len(writes),1);self.assertEqual(self.srv.assistant.store.memory(),[])

    def test_new_editor_survives_late_receipt_list_failure_and_fresh_list_remains_current(self):
        self.fill();entered,release=Event(),Event();writes=[]
        original=Handler.reply
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body);entered.set()
                if not release.wait(20):raise AssertionError("create reply not released")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",hold):
            try:
                self.submit();self.held(entered);[row]=writes
                self.fill("Next unsaved independent note")
                self.pause_list.set();release.set();self.held(self.list_held)
                self.fields("Next unsaved independent note")
                card=self.card(row)
                self.b.expect(f"{card}?.textContent.includes({json.dumps(row['text'])})&&"
                              "document.querySelector('#notice').textContent.includes('上一条记忆已保存')&&"
                              "document.querySelector('#notice').textContent.includes('尚未保存')&&"
                              "!document.querySelector('#memForm button').disabled",
                              "verified memory receipt depended on list or erased new editor")
            finally:release.set();self.release_list.set()
            self.b.expect("document.querySelector('#notice').textContent.includes('其他变化暂未核对')","list outage overwrote acknowledgement")
        self.api.request(ROUTE,{"id":row["id"],"text":EDIT,"if_match":memory_match(row["id"],row["text"])})
        self.poll();self.b.expect(f"{self.card(row)}?.textContent.includes({json.dumps(EDIT)})","historic receipt masked a fresh real edit")
        self.api.request(ROUTE,{"id":row["id"],"delete":True,"if_match":memory_match(row["id"],EDIT)})
        self.poll();self.b.expect(f"!{self.card(row)}","historic receipt masked a fresh real deletion")
        self.fields("Next unsaved independent note");self.assertEqual(len(writes),1)

    def test_epoch_change_during_hash_never_dispatches_old_or_new_epoch(self):
        self.fill();attempts=[]
        original=AssistantAPI.handle
        def handle(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST" and path==ONCE:attempts.append(payload)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            self.b.act("""{const digest=crypto.subtle.digest.bind(crypto.subtle);
                window.memHashHeld=false;window.memHashRelease=null;
                crypto.subtle.digest=(...args)=>{if(window.memHashHeld)return digest(...args);
                window.memHashHeld=true;return new Promise(resolve=>window.memHashRelease=()=>digest(...args).then(resolve));};}""")
            self.submit()
            self.b.expect("window.memHashHeld&&!!window.memHashRelease","actual digest not held")
            old=self.srv.assistant
            self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
            self.poll();epoch=self.api.request(BASE)["memory_create_epoch"]
            self.b.expect(f"state.memory_create_epoch==={json.dumps(epoch)}","new epoch not in actual overview")
            self.b.act("window.memHashRelease()")
            self.b.expect("document.querySelector('#notice').textContent.includes('本机服务已变化，未新增记忆')&&"
                          "!document.querySelector('#memForm button').disabled&&"
                          f"!sessionStorage.getItem({json.dumps(KEY)})","old hash silently switched epoch or submitted")
            self.fields(TEXT)
        self.assertEqual(attempts,[]);self.assertEqual(self.srv.assistant.store.memory(),[])


if __name__=="__main__":
    private_display()
    names=("test_lost_same_tab_current_edit_exact_mismatch_explicit_stop_then_delete",
           "test_late_post_after_edit_and_late_read_after_delete_never_restore",
           "test_old_pointer_after_actual_api_epoch_rotation_cannot_create_or_replay",
           "test_new_editor_survives_late_receipt_list_failure_and_fresh_list_remains_current",
           "test_epoch_change_during_hash_never_dispatches_old_or_new_epoch")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(MemoryCreate(n) for n in names)).wasSuccessful())
