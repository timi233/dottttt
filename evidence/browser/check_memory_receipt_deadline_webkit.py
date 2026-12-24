"""Actual WebKit/HTTP one-shot receipt control on both sides of the 12s deadline.

This does not emulate Edge or claim why the hosted Edge receipt was lost.
The real timer, actual committed local write, and actual fetch signal are
observed; the fixture only holds the outgoing HTTP receipt after commit.
"""
import json
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.check_memory_create_once_webkit import MemoryCreate, ONCE, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class MemoryDeadline(MemoryCreate):
    def install_probe(self):
        # Observe only category, elapsed time and response status. Do not
        # read/replace the response body, change timeout or retry fetch.
        self.b.act("""{
          const real=window.fetch.bind(window);window.memoryTiming=[];
          window.fetch=(path,opts)=>{
            if(path!=="/api/assistant/memory/once")return real(path,opts);
            const start=performance.now(),probe={duration:null,status:null,rejected:false,aborted:false};
            window.memoryTiming.push(probe);
            return real(path,opts).then(response=>{
              probe.duration=performance.now()-start;probe.status=response.status;return response;
            },error=>{
              probe.duration=performance.now()-start;probe.rejected=true;
              probe.aborted=opts?.signal?.aborted===true;throw error;
            });
          };
        }""")

    def test_actual_committed_slow_response_before_deadline_preserves_new_editor(self):
        self.fill();self.install_probe()
        entered,release=Event(),Event();writes=[];held_at=[]
        original=Handler.reply
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body);held_at.append(monotonic());entered.set()
                if not release.wait(25):raise AssertionError("fixture never released slow receipt")
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",hold):
            try:
                # Epoch acquisition before create is genuine; the next
                # independent read occurs while the committed reply is held.
                epoch=self.api.request(BASE)["memory_create_epoch"]
                self.submit();self.held(entered);[row]=writes
                self.assertEqual(self.api.request(BASE)["memory"],[row])
                self.assertEqual(self.api.request(BASE)["memory_create_epoch"],epoch)
                self.fill("Next unsaved independent note")
                self.b.spin(3)
                delay=monotonic()-held_at[0]
                release.set()
                self.b.expect("window.memoryTiming.length===1&&window.memoryTiming[0].status===200&&"
                              "window.memoryTiming[0].duration>=2500&&window.memoryTiming[0].duration<12000&&"
                              "!window.memoryTiming[0].aborted&&"
                              "document.querySelector('#notice').textContent.includes('上一条记忆已保存')&&"
                              "document.querySelector('#notice').textContent.includes('尚未保存')&&"
                              "document.querySelector('#memoryReviewPending').hidden&&"
                              "!document.querySelector('#memForm button').disabled",
                              "slow valid reply within deadline failed to confirm original")
                self.fields("Next unsaved independent note")
                print(f"ACTUAL_WEBKIT_BEFORE_DEADLINE committed_hold_s={delay:.3f} response=200 confirmed=1",flush=True)
            finally:release.set()
        self.assertEqual(self.api.request(BASE)["memory"],writes)

    def test_actual_deadline_abort_never_claims_success_then_manual_exact_read(self):
        self.fill();self.install_probe()
        entered,release=Event(),Event();writes=[];posts=[];reads=[];held_at=[]
        original_reply=Handler.reply;original_handle=AssistantAPI.handle
        def record(api,method,path,payload=None):
            if api is self.srv.assistant:
                if method=="POST" and path==ONCE:posts.append(dict(payload))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original_handle(api,method,path,payload)
        def hold(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ONCE and status==200:
                writes.append(body);held_at.append(monotonic());entered.set()
                if not release.wait(30):raise AssertionError("fixture never released expired receipt")
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",record),patch.object(Handler,"reply",hold):
            try:
                self.submit();self.held(entered);[row]=writes;[payload]=posts
                self.assertEqual(self.api.request(BASE)["memory"],[row])
                self.fill("Next unsaved independent note")
                # Do not fake/clamp the browser's timer. Allow the real
                # AbortController deadline to expire in the real engine.
                self.b.spin(11)
                self.b.expect("window.memoryTiming.length===1&&window.memoryTiming[0].rejected&&"
                              "window.memoryTiming[0].aborted&&window.memoryTiming[0].duration>=11900&&"
                              "document.querySelector('#notice').textContent.includes('记忆保存未确认')&&"
                              "!document.querySelector('#memForm button').disabled&&"
                              "!document.querySelector('#memoryReviewPending').hidden",
                              "actual elapsed deadline did not retain uncertainty")
                delay=monotonic()-held_at[0]
                self.pointer(payload,row);self.fields("Next unsaved independent note")
                self.assertEqual(reads,[])
                self.assertEqual(len(posts),1)
                release.set()
                self.poll();self.pending_card(row)
                # A repeat click while original is unknown must not race the
                # late response or enqueue the new draft, even if same text.
                self.submit()
                self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原记忆编号')",
                              "elapsed create allowed another write")
                self.assertEqual(len(posts),1)
                self.check()
                self.b.expect("document.querySelector('#memoryReviewPending').hidden&&"
                              "document.querySelector('#notice').textContent.includes('已核对：原编号的记忆在读取时存在')&&"
                              "!document.querySelector('#memForm button').disabled",
                              "manual exact read did not recover genuinely saved current row")
                self.fields("Next unsaved independent note")
                self.assertEqual(reads,[ROUTE+"/"+row["id"]])
                print(f"ACTUAL_WEBKIT_AFTER_DEADLINE committed_hold_s={delay:.3f} aborted=1 manual_read=1",flush=True)
            finally:release.set()
        self.assertEqual(len(posts),1)
        self.assertEqual(self.api.request(BASE)["memory"],writes)


if __name__=="__main__":
    private_display()
    names=("test_actual_committed_slow_response_before_deadline_preserves_new_editor",
           "test_actual_deadline_abort_never_claims_success_then_manual_exact_read")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(MemoryDeadline(n) for n in names)).wasSuccessful())
