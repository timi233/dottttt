"""Actual WebKit/HTTP one-shot receipt control on both sides of the 12s deadline.

This does not emulate Edge or claim why the hosted Edge receipt was lost.
The real timer, actual committed local write, and actual fetch signal are
observed; the fixture only holds the outgoing HTTP receipt after commit.
"""
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import AssistantAPI as Client, BASE
from evidence.browser.check_memory_create_once_webkit import MemoryCreate, ONCE, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler, serve
from test_task_alerts import running_httpd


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
        button="document.querySelector('#memForm button[type=submit]')"
        self.b.expect(f"{button}.textContent==='保存记忆'&&!{button}.disabled", "idle save control not ready")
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
                # Real pending DOM control remains in place, but its idle
                # accessible name is no longer present. Looking it up by
                # that old name would wait for the held response itself.
                self.b.expect(f"{button}.textContent==='正在保存…'&&{button}.disabled&&"
                              "window.memoryTiming[0].status===null",
                              "stable submit must be disabled and renamed before release")
                self.fill("Next unsaved independent note")
                self.fields("Next unsaved independent note")
                self.b.expect(f"{button}.textContent==='正在保存…'&&{button}.disabled",
                              "editing must not restore the idle submit label or resend")
                self.b.spin(3)
                delay=monotonic()-held_at[0]
                release.set()
                self.b.expect("window.memoryTiming.length===1&&window.memoryTiming[0].status===200&&"
                              "window.memoryTiming[0].duration>=2500&&window.memoryTiming[0].duration<12000&&"
                              "!window.memoryTiming[0].aborted&&"
                              "document.querySelector('#notice').textContent.includes('上一条记忆已保存')&&"
                              "document.querySelector('#notice').textContent.includes('尚未保存')&&"
                              "document.querySelector('#memoryReviewPending').hidden&&"
                              f"{button}.textContent==='保存记忆'&&!{button}.disabled",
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


@contextmanager
def same_origin_service(db,port):
    # Reuse the established startup/drain/join fixture. Only select the actual
    # port opened by the first lifetime; the real server/store run unchanged.
    def boot(path,_ephemeral,**options):
        return serve(path,port,**options)
    with patch("test_task_alerts.serve",boot):
        with running_httpd(db) as app:
            assert app.server_port==port or port==0
            yield app


class MemoryDeadlineRestart(MemoryDeadline):
    def setUp(self):
        # Keep the actual ephemeral browser lifetime independent of both
        # server lifetimes. No synthetic interval or response replacement.
        stack=self.enterContext(ExitStack())
        self.folder=Path(stack.enter_context(TemporaryDirectory()))
        cert=self.folder/"leaf.pem"
        subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=Disposable Memory Restart","-keyout",str(self.folder/"key"),
                        "-out",str(cert)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
        self.b=Browser(stack,cert)

    def test_actual_expired_receipt_cold_restart_same_tab_only_explicit_exact_read(self):
        db=self.folder/"assistant.sqlite"
        entered,release,attempted=Event(),Event(),Event()
        posts,writes,reads,services=[],[],[],[]
        original_handle,original_reply=AssistantAPI.handle,Handler.reply
        held_at=[]
        next_text="下一条尚未保存的合成正文"
        def record(api,method,path,payload=None):
            if any(api is app.assistant for app in services):
                if method=="POST" and path in (ROUTE,ONCE):posts.append((path,dict(payload)))
                if method=="GET" and path.startswith(ROUTE+"/"):reads.append(path)
            return original_handle(api,method,path,payload)
        def hold(handler,status,body,html=False):
            if (services and handler.server is services[0] and handler.command=="POST" and
                    handler.path==ONCE and status==200):
                writes.append(body);held_at.append(monotonic());entered.set()
                try:
                    if not release.wait(30):raise AssertionError("expired response not released")
                    return original_reply(handler,status,body,html)
                finally:attempted.set()
            return original_reply(handler,status,body,html)
        def unknown():
            self.b.expect("document.querySelector('#notice').textContent.includes('记忆保存未确认')&&"
                          "!document.querySelector('#memoryReviewPending').hidden&&"
                          "!document.querySelector('#memForm button').disabled&&"
                          "window.memoryTiming.length===1&&window.memoryTiming[0].status===null&&"
                          "window.memoryTiming[0].rejected&&window.memoryTiming[0].aborted&&"
                          "window.memoryTiming[0].duration>=11900",
                          "real expired fetch did not remain unknown")
        with patch.object(AssistantAPI,"handle",record),patch.object(Handler,"reply",hold):
            with same_origin_service(db,0) as first:
                services.append(first);port=first.server_port;client=Client(port)
                old_epoch=client.request(BASE)["memory_create_epoch"]
                origin=f"http://127.0.0.1:{port}"
                url=origin+"/assistant"
                self.b.navigate(url)
                self.b.expect(f"state.ready&&state.memory_create_epoch==={json.dumps(old_epoch)}&&"
                              "!document.querySelector('#memForm button').disabled","first actual server not ready")
                self.fill();self.install_probe()
                try:
                    self.submit();self.held(entered)
                    [row]=writes;[(path,payload)]=posts
                    self.assertEqual(path,ONCE)
                    self.assertEqual(payload["creation_epoch"],old_epoch)
                    self.assertEqual(client.request(BASE)["memory"],[row])
                    self.fill(next_text);self.b.spin(11);unknown()
                    hold=monotonic()-held_at[0]
                    self.fields(next_text);self.pointer(payload,row)
                    self.pending_card(row);self.assertEqual(reads,[])
                    release.set();self.held(attempted);self.b.spin(.3);unknown()
                    self.pointer(payload,row);self.fields(next_text);self.pending_card(row)
                    self.submit()
                    self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原记忆编号')",
                                  "late response authorized another create")
                    self.assertEqual(posts,[(ONCE,payload)]);self.assertEqual(reads,[])
                    self.assertEqual(client.request(BASE)["memory"],[row])
                finally:release.set()
                # Preserve the real same-tab session across deliberate page
                # reload; no plaintext next editor is stored or claimed to be
                # recovered. No POST or exact read has verified the receipt.
                self.b.navigate("about:blank")
                self.b.expect("location.href==='about:blank'","old document did not leave")
            self.assertEqual(first.socket.fileno(),-1)
            # Full old service shutdown is distinct from merely constructing
            # a new AssistantAPI around the old still-live SQLite connection.
            with self.assertRaises(sqlite3.ProgrammingError):first.assistant.store.memory()
            with same_origin_service(db,port) as second:
                services.append(second);client=Client(port)
                self.assertIsNot(first.assistant.store,second.assistant.store)
                snapshot=client.request(BASE);new_epoch=snapshot["memory_create_epoch"]
                self.assertNotEqual(new_epoch,old_epoch)
                self.assertEqual(snapshot["memory"],[row])
                self.b.navigate(url)
                self.b.expect(f"state.ready&&state.memory_create_epoch==={json.dumps(new_epoch)}&&"
                              "document.querySelector('#memoryReviewStatus').textContent.includes('本机服务已经变化')&&"
                              "!document.querySelector('#memoryReviewPending').hidden&&"
                              "document.querySelector('#memPanel').open","same tab lost unresolved receipt after cold restart")
                self.pointer(payload,row);self.pending_card(row);self.fields("")
                self.assertEqual(posts,[(ONCE,payload)]);self.assertEqual(reads,[])
                # User edits a new draft after intentional reload; the old
                # uncertain create must still prevent any new write until the
                # one explicit, read-only, exact-id check succeeds.
                self.fill(next_text);self.submit()
                self.b.expect("document.querySelector('#notice').textContent.includes('先只读核对原记忆编号')",
                              "cold restart authorized replay")
                self.assertEqual(posts,[(ONCE,payload)]);self.assertEqual(reads,[])
                self.check()
                self.b.expect("document.querySelector('#memoryReviewPending').hidden&&"
                              "document.querySelector('#notice').textContent.includes('已核对：原编号的记忆在读取时存在')&&"
                              "document.querySelector('#notice').textContent.includes('尚未保存')&&"
                              "!document.querySelector('#memForm button').disabled",
                              "explicit exact read failed to confirm current committed original")
                self.fields(next_text)
                self.assertEqual(reads,[ROUTE+"/"+row["id"]])
                self.assertEqual(posts,[(ONCE,payload)]);self.assertEqual(writes,[row])
                self.assertEqual(client.request(BASE)["memory"],[row])
                self.b.navigate(url)
                self.b.expect(f"state.ready&&state.memory_create_epoch==={json.dumps(new_epoch)}&&"
                              "document.querySelector('#memoryReviewPending').hidden&&"
                              f"!sessionStorage.getItem('dottttt.review-create.memory.v1')&&{self.card(row)}&&"
                              f"{self.card(row)}.querySelectorAll('button').length===2","verified pointer restored or row missing after reload")
                self.assertEqual(posts,[(ONCE,payload)]);self.assertEqual(reads,[ROUTE+"/"+row["id"]])
                self.assertEqual(client.request(BASE)["memory"],[row])
        print(f"ACTUAL_WEBKIT_DEADLINE_COLD_RESTART committed_hold_s={hold:.3f} aborted=1 "
              "actual_service_lifetimes=2 one_post=1 explicit_exact_read=1 durable_rows=1",flush=True)


if __name__=="__main__":
    private_display()
    names=("test_actual_committed_slow_response_before_deadline_preserves_new_editor",
           "test_actual_deadline_abort_never_claims_success_then_manual_exact_read")
    suite=unittest.TestSuite(MemoryDeadline(n) for n in names)
    suite.addTest(MemoryDeadlineRestart("test_actual_expired_receipt_cold_restart_same_tab_only_explicit_exact_read"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
