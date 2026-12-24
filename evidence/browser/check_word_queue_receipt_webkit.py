"""Opt-in real WebKit/SQLite same-name DOCX queue result, private synthetic only.

Run: bash evidence/mobile/run_webkit_relay_draft.sh word-queue-receipt
Hold one obsolete list HTTP response; the actual offline worker still settles.
"""
import base64
import json
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.office.docx_fixture import QUERY, document
from server import Handler, Workbench


class WordQueueReceipt(DashboardPollWebKit):
    def exercise(self, mode):
        b, origin = self.b, f"http://127.0.0.1:{self.srv.server_port}"
        docs = [document("编号：北", "负责人：北组"),
                document("编号：南", "", "负责人：南组"),
                document("编号：复核", "", "负责人：南组")]
        hold, release, worker_enter, work_release, detail_held, detail_release = (Event() for _ in range(6))
        created, uploads, exact_reads = [], [], []
        original_reply, original_process = Handler.reply, Workbench._process

        def reply(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.path == "/" and html and handler.command == "GET":
                    # Drive the stock 2500ms passive callback at a known
                    # moment; neither fetch, result nor DOM is substituted.
                    clock = (b"const nativeInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>{"
                             b"if(ms===2500){window.stepWordPoll=()=>fn(...args);return 0;}"
                             b"return nativeInterval(fn,ms,...args);};")
                    body=body.replace(b"'use strict';",b"'use strict';"+clock,1)
                if handler.path == "/api/tasks" and handler.command == "POST":
                    self.assertEqual(status,201);created.append(body["batch_id"])
                if handler.path == "/api/tasks" and handler.command == "GET" and hold.is_set() and not release.is_set():
                    hold.clear()
                    # The real list snapshot was already produced, before
                    # the upload. Keep only the response transport pending.
                    self.list_held.set()
                    if not release.wait(18):raise AssertionError("fixture list response not released")
                elif created and handler.path == "/api/tasks/"+created[0]+"/files" and handler.command == "POST":
                    self.assertEqual(status,200);uploads.append(body)
                elif created and handler.path == "/api/tasks/"+created[0] and handler.command == "GET" and "WebKit" in handler.headers.get("User-Agent",""):
                    exact_reads.append(body["state"])
                    if len(exact_reads)==1 and mode=="wrong-id":
                        key=body["batch_id"]
                        body={**body, "batch_id":("1" if key[0]=="0" else "0")+key[1:]}
                    elif len(exact_reads)==1 and mode=="switch":
                        detail_held.set()
                        if not detail_release.wait(10):raise AssertionError("fixture exact read not released")
            return original_reply(handler,status,body,html)

        def process(wb,key,scope):
            if wb is self.srv.workbench and key in created:
                worker_enter.set()
                if not work_release.wait(12):raise AssertionError("fixture worker not released")
            return original_process(wb,key,scope)

        def browser_measure():
            b.act("document.title='word-measure:'+JSON.stringify([window.wordElapsed,document.querySelector('#state').textContent,document.querySelector('#hint').textContent])")
            end=monotonic()+1
            while monotonic()<end:
                b.spin(.02)
                title=b._title(b.view)
                if title and title.startswith(b"word-measure:"):
                    return json.loads(title.decode()[len("word-measure:"):])
            self.fail("private browser measurement not returned")

        with patch.object(Handler,"reply",reply),patch.object(Workbench,"_process",process):
            try:
                b.navigate(origin+"/")
                b.expect("window.stepWordPoll && !document.querySelector('#create').disabled && "
                         "document.querySelector('#modeBadge').textContent.includes('离线')","stock workbench did not open")
                b.act("document.querySelector('#new').click();document.querySelector('#prompt').value="+json.dumps(QUERY)+
                      ";document.querySelector('#count').value='3';document.querySelector('#create').click()")
                b.expect("document.querySelector('#counts').textContent==='已就绪 0 / 3' && "
                         "!document.querySelector('#picker').disabled","real task creation")
                [key]=created
                hold.set();b.act("window.stepWordPoll()");self.held(self.list_held)
                files=[base64.b64encode(blob).decode() for blob in docs]
                b.act("const dt=new DataTransfer();for(const s of "+json.dumps(files)+")"
                      "{const bytes=Uint8Array.from(atob(s),c=>c.charCodeAt(0));"
                      "dt.items.add(new File([bytes],'交接.docx',{type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}))}"
                      "document.querySelector('#picker').files=dt.files;window.wordElapsed=null;"
                      "const wordStart=performance.now();"
                      "new MutationObserver(()=>{if(window.wordElapsed===null&&document.querySelector('#state').textContent==='已完成'&&"
                      "document.querySelector('#hint').textContent==='原文字段核对 · 未调用模型'&&"
                      "document.querySelectorAll('#wordCitationLinks button').length===3)"
                      "window.wordElapsed=performance.now()-wordStart}).observe(document.querySelector('#detail'),{subtree:true,childList:true,attributes:true,characterData:true});"
                      "document.querySelector('#upload').click()")
                started=monotonic()
                self.held(worker_enter)
                b.expect("document.querySelector('#counts').textContent==='已就绪 3 / 3' && "
                         "['已排队','处理中'].includes(document.querySelector('#state').textContent) && "
                         "document.querySelector('#notice').textContent==='附件已添加。'","exact final upload receipt")
                self.assertEqual(len(uploads),3)
                self.assertFalse(release.is_set())
                work_release.set()
                # Independent read of the actual durable task outcome.
                while monotonic()-started<4:
                    row=self.api.request("/api/tasks/"+key)
                    if row["state"]=="complete":break
                    b.spin(.025)
                self.assertEqual(row["state"],"complete")
                durable_ms=(monotonic()-started)*1000
                self.assertLess(durable_ms,4000)
                if mode=="switch":
                    self.held(detail_held)
                    b.act("document.querySelector('#new').click();document.querySelector('#prompt').value='New unsent fixture draft'")
                    b.expect("document.querySelector('#detail').hidden && !document.querySelector('#compose').hidden && "
                             "document.querySelector('#prompt').value==='New unsent fixture draft'","explicit switch to new composer")
                    detail_release.set()
                    b.spin(1.1)
                    self.assertEqual(len(exact_reads),1)
                    b.expect("document.querySelector('#detail').hidden && document.querySelector('#prompt').value==='New unsent fixture draft'",
                             "late exact read displaced a new composer")
                    self.assertEqual(len(uploads),3)
                    return
                if mode=="wrong-id":
                    b.spin(1.2)
                    self.assertEqual(len(exact_reads),1)  # mismatched read stops this short lane
                    elapsed,state,_=browser_measure()
                    self.assertIsNone(elapsed)
                    self.assertIn(state,("已排队","处理中"))
                    self.assertEqual(len(uploads),3)
                else:
                    while monotonic()-started<5:b.spin(.025)
                    elapsed, state, hint=browser_measure()
                    print(f"real worker durable={durable_ms:.1f}ms, browser full receipt={elapsed}ms, state={state}; "
                          f"exact read states={exact_reads}",flush=True)
                    self.assertIsNotNone(elapsed,"durable Word result remained hidden behind obsolete list at 5s")
                    self.assertLessEqual(elapsed,5000)
                    self.assertEqual((state,hint),("已完成","原文字段核对 · 未调用模型"))
            finally:
                work_release.set();release.set();detail_release.set()
            b.spin(.25)
            if mode=="wrong-id":
                b.act("window.stepWordPoll()")  # ordinary list polling remains available

            b.expect("document.querySelector('#state').textContent==='已完成' && "
                     "document.querySelectorAll('#wordCitationLinks button').length===3",
                     "late obsolete list regressed authoritative terminal receipt")
            b.act("[...document.querySelectorAll('#wordCitationLinks button')].find(e=>e.textContent==='查看附件 2 · 正文第 3 段').click()")
            b.expect("document.querySelector('#sourceBody mark')?.textContent==='正文第 3 段：负责人：南组' && "
                     "document.querySelector('#sourceBody').textContent.includes('编号：南')","exact same-name second source")
            b.act("document.querySelector('#sourceClose').click();"
                  "[...document.querySelectorAll('#wordCitationLinks button')].find(e=>e.textContent==='查看附件 3 · 正文第 3 段').click()")
            b.expect("document.querySelector('#sourceBody mark')?.textContent==='正文第 3 段：负责人：南组' && "
                     "document.querySelector('#sourceBody').textContent.includes('编号：复核') && "
                     "!document.querySelector('#sourceBody').textContent.includes('编号：南')","exact same-name third source")
            self.assertEqual(len(uploads),3)

    def test_auto_sealed_word_result_does_not_wait_for_obsolete_list(self):
        self.exercise("positive")

    def test_wrong_exact_identity_stops_fast_read_without_showing_receipt(self):
        self.exercise("wrong-id")

    def test_switch_cancels_fast_read_and_preserves_new_editor(self):
        self.exercise("switch")


if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(WordQueueReceipt(name) for name in (
        "test_auto_sealed_word_result_does_not_wait_for_obsolete_list",
        "test_wrong_exact_identity_stops_fast_read_without_showing_receipt",
        "test_switch_cancels_fast_read_and_preserves_new_editor"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
