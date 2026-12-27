"""Genuine mixed table row preview in ordinary WebKit/HTTP/SQLite.

Fixtures use the already-installed pinned stock Word writer, and the existing
private runner. No other Office app, customer data, model, or external network.
"""
from base64 import b64encode
from contextlib import closing, contextmanager
import json
import sqlite3
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, TextTestRunner, defaultTestLoader, skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_direct_chat_receipt_webkit import type_keys
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from server import Handler
from test_attachment_typed_field import txt, src, book, cols, typed_row, word
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table

K="柜架"
QUESTION=f"三份附件的「{K}」是什么？"
A_VAL="西仓29"
B_VAL="东仓13"
HEADER=("字段","值")
TASKS="/api/tasks"


@skipUnless(DOCX_AVAILABLE, "requires existing pinned python-docx 1.2.0 fixture writer")
class WordTableSource(TestCase):
    setUp=dashboard.DashboardPollWebKit.setUp
    held=dashboard.DashboardPollWebKit.held

    def create(self, thread, value, *, first, paragraph=False):
        if paragraph:
            _,raw,_=word('说明：普通正文',f'{K}：{value}')
        elif first:
            raw=stock_table((HEADER,("无关字段","NEVER-SHOW-ROW")),
                            (("Field","Value"),("旁项","NEVER-SHOW-OTHER"),(K,value)))
        else:
            raw=stock_table((HEADER,(K,value),("旁项","NEVER-SHOW-SECOND")))
        entries=(txt("记录："+("初稿" if first else "另稿")+f"\n{K}："+value),
                 src("同名检查单.docx",raw),
                 book(cols(3,"旁项","NEVER-SHOW-SHEET"),cols(7,K,value),typed_row(8,"库存","n","3")))
        rid=uuid4().hex
        manifest=[{"filename":name,"sha256":digest} for name,_,digest in entries]
        path=BASE+"/threads/"+thread+"/attachment-batches"
        task=self.api.request(path,{"request_id":rid,"instruction":QUESTION,"expected":3,"files":manifest},
                              source_preview=True)["batch_id"]
        for index,(name,data,_) in enumerate(entries):
            self.api.request(TASKS+"/"+task+"/files",{"event_id":rid+":"+str(index),"filename":name,
                             "data":b64encode(data).decode()},source_preview=True)
        deadline=monotonic()+8
        while monotonic()<deadline:
            detail=self.api.request(TASKS+"/"+task)
            if detail["state"] in ("complete","failed"):
                break
            sleep(.015)
        self.assertEqual((detail["state"],detail["result"]["mode"]),("complete","literal-fields"))
        self.assertEqual(detail["result"]["files"],manifest)
        self.assertIn(value,detail["result"]["text"])
        self.assertIn('正文第 2 段' if paragraph else f"正文第 {2 if first else 1} 张表，第 {3 if first else 2} 行",detail["result"]["text"])
        return task,entries,detail

    def seed(self,*,paragraph=False):
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        threads=[self.api.request(BASE+"/threads",{"title":"合成同名会话"})["id"] for _ in range(2)]
        self.case_a=self.create(threads[0],A_VAL,first=True,paragraph=paragraph)
        self.case_b=self.create(threads[1],B_VAL,first=False)
        self.threads=threads
        self.path_a=TASKS+"/"+self.case_a[0]+"/sources/1"
        self.path_b=TASKS+"/"+self.case_b[0]+"/sources/1"
        self.traffic,self.proofs=[],[]
        self.drop=Event();self.pause=Event();self.arrived=Event();self.release_preview=Event()
        self.fault=None

    @contextmanager
    def observe(self):
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                self.traffic.append((handler.command,handler.path,status))
                if handler.command=="GET" and handler.path=="/" and html:
                    clock=(b"const nativeInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>"
                           b"ms===2500?(window.testWorkbenchPoll=()=>fn(...args),0):nativeInterval(fn,ms,...args);")
                    body=body.replace(b"'use strict';",b"'use strict';"+clock,1)
                if handler.command=="GET" and handler.path==TASKS and self.drop.is_set():
                    return original(handler,503,{"error":"synthetic overview outage"},html)
                if handler.command=="POST" and handler.path in (self.path_a,self.path_b) and status==200:
                    self.proofs.append((handler.path,body))
                    if self.pause.is_set() and handler.path==self.path_a:
                        self.arrived.set()
                        if not self.release_preview.wait(16):
                            raise AssertionError("held actual row preview not released")
                    if self.fault:
                        body=self.fault(body)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                yield
            finally:
                self.release_preview.set()

    def opens(self,task):
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
        self.b.expect(f"window.testWorkbenchPoll&&selected==='{task}'&&!el('result').hidden&&"
                      "el('instruction').textContent==="+json.dumps(QUESTION)+"&&"
                      "document.querySelectorAll('#sources button').length===3",
                      "genuine selected mixed result and source manifest not ready")
        self.b.expect("el('sourcePreview').hidden","task selected without explicit preview should not show original")

    def choose(self,task):
        self.b.act(f'document.querySelector(\'#list [data-task-id="{task}"] button\').click()')
        self.b.expect(f"selected==='{task}'&&!el('result').hidden&&el('sourcePreview').hidden",
                      "exact same-caption task selection retained prior preview")

    def activate(self):
        self.b.act("el('hashes').open=true;window.wordTrigger=el('sources').querySelectorAll('button')[1];"
                   "window.wordTrigger.focus()")
        self.b.expect("document.activeElement===window.wordTrigger&&window.wordTrigger.getAttribute('aria-label')==='查看原文：同名检查单.docx'",
                      "exact original slot keyboard target missing")
        press_return(self.b.view)

    def preview(self,*,first):
        table,row,value=(2,3,A_VAL) if first else (1,2,B_VAL)
        text=f"正文第 {table} 张表，第 {row} 行（字段第 1 列 / 值第 2 列）\n字段：{K}\n值：{value}"
        self.b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent==="+json.dumps(text)+
                      "&&el('sourceBody').getAttribute('aria-label')==='Word 表格字段原值'&&"
                      "el('sourceStatus').textContent.includes('仅显示本次核对字段所在的 Word 表格一行')&&"
                      "el('sourceLineForm').hidden&&el('sourceFindForm').hidden&&"
                      "!el('sourceBody').querySelector('img,script,a,table')&&"
                      "!el('sourcePreview').textContent.includes('NEVER-SHOW')",
                      "actual exact Word row was refused, rendered as arbitrary text, or exposed unrelated content")
        return text

    def poll(self):
        self.b.act("window.pollSettled=false;Promise.resolve(window.testWorkbenchPoll()).then(()=>window.pollSettled=true)")
        self.b.expect("window.pollSettled===true&&!passiveRefreshPending","actual ordinary periodic overview did not settle")

    def assert_pristine(self,*,changed=None):
        self.assertEqual(self.srv.assistant.store.history(self.threads[0]),[])
        self.assertEqual(self.srv.assistant.store.history(self.threads[1]),[])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(set(db.execute("SELECT id FROM workbench_tasks").fetchall()),
                             {(self.case_a[0],),(self.case_b[0],)})
            for task,entries,_ in (self.case_a,self.case_b):
                originals=[(n,data if changed!=(task,i) else data+b"!",digest)
                           for i,(n,data,digest) in enumerate(entries)]
                self.assertEqual(db.execute("SELECT filename,content,digest FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall(), originals)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone(),(2,))
        self.model.assert_not_called()
        self.assertTrue(all(method=="GET" or path in (self.path_a,self.path_b)
                            for method,path,_ in self.traffic))

    def test_exact_selected_row_keyboard_and_no_implicit_read(self):
        self.seed()
        with self.observe():
            self.opens(self.case_a[0])
            self.b.act("el('hashes').open=true")
            self.b.spin(.1)
            self.assertFalse([r for r in self.traffic if r[0]=="POST"])
            self.activate()
            self.preview(first=True)
            self.b.expect("document.activeElement.id==='sourceBody'&&document.documentElement.scrollWidth<=innerWidth",
                          "actual selected row not focusable/readable at 390px")
            self.poll()
            self.preview(first=True)
            self.b.expect("document.activeElement.id==='sourceBody'","unchanged verified batch refresh moved source focus")
            self.assertEqual(len(self.proofs),1)
            keypress(self.b,0xff1b)
            self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&document.activeElement===window.wordTrigger",
                          "Escape didn't clear selected row and restore exact source button")
            self.choose(self.case_b[0]);self.activate()
            self.preview(first=False)
        # Two actual browser POSTs, each one exact slot, not a source list or workbook.
        self.assertEqual([(path,status) for method,path,status in self.traffic if method=="POST"],
                         [(self.path_a,200),(self.path_b,200)])
        for (path,result),(task,entries,_),coords,value in zip(
                self.proofs,(self.case_a,self.case_b),((2,3),(1,2)),(A_VAL,B_VAL)):
            self.assertEqual(result["word_table_locator"],{"task_id":task,"attachment":2,"filename":entries[1][0],
                "sha256":entries[1][2],"table":coords[0],"row":coords[1],"field_column":1,"value_column":2})
            self.assertEqual((result["kind"],result["field"],result["value"]),("word_table",K,value))
        self.assert_pristine()

    def test_adjacent_mixed_word_paragraph_remains_normal_original_with_navigator(self):
        self.seed(paragraph=True)
        with self.observe():
            self.opens(self.case_a[0]);self.activate()
            self.b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent.includes('正文第 2 段：柜架：西仓29')&&"
                          "el('sourceBody').getAttribute('aria-label')==='附件原文'&&"
                          "el('sourceStatus').textContent.includes('Word 主正文')&&"
                          "!el('sourceFindForm').hidden&&!el('sourceLineForm').hidden",
                          "new typed table gate disrupted genuine ordinary mixed Word paragraph preview")
            self.assertEqual(len(self.proofs),1)
            self.assertEqual(self.proofs[0][1]['kind'],'docx')
            self.assertEqual(self.proofs[0][1]['word_locator']['task_id'],self.case_a[0])
        self.assert_pristine()

    def test_wrong_identity_columns_and_text_rejected_after_actual_read(self):
        self.seed()
        with self.observe():
            self.opens(self.case_a[0])
            self.activate()
            self.preview(first=True)
            for changes in ({"task_id":self.case_b[0]},{"attachment":1},{"filename":"wrong.docx"},
                            {"sha256":self.case_b[1][1][2]},{"row":1},{"value_column":1},{"extra":"private"}):
                self.fault=lambda row,changes=changes:{**row,"word_table_locator":{**row["word_table_locator"],**changes}}
                self.activate()
                self.b.expect("!el('sourcePreview').hidden&&el('sourceBody').hidden&&el('sourceBody').textContent===''&&"
                              "el('sourceStatus').textContent.includes('未显示原文')",
                              "a malformed table binding exposed prior or current original")
            self.fault=lambda row:{**row,"text":row["text"]+"\nNEVER-SHOW-OTHER"}
            self.activate()
            self.b.expect("el('sourceBody').hidden&&el('sourceBody').textContent===''&&el('sourceStatus').textContent.includes('未显示原文')",
                          "extra unbound text in a typed receipt was revealed")
            self.fault=lambda row:{"kind":"docx","text":row["text"]}
            self.activate()
            self.b.expect("el('sourceBody').hidden&&el('sourceBody').textContent===''&&el('sourceStatus').textContent.includes('未显示原文')",
                          "unbound downgrade was mistaken for a normal mixed Word original")
            self.fault=None
            self.activate();self.preview(first=True)
        self.assertEqual(len(self.proofs),11)
        self.assert_pristine()

    def test_verified_preview_retired_on_actual_sibling_digest_failure(self):
        self.seed()
        with self.observe():
            self.opens(self.case_a[0]);self.activate();self.preview(first=True)
            task,entries,_=self.case_a
            # An imported/corrupted sibling makes this whole-batch evidence
            # unusable even though the selected Word bytes remain untouched.
            with closing(sqlite3.connect(self.srv.workbench.db_path)) as db, db:
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND seq=(SELECT MAX(seq) FROM files WHERE batch_id=?)",
                           (entries[2][1]+b"!",task,task))
            self.assertEqual(self.api.request(TASKS+"/"+task)["state"],"failed")
            self.poll()
            self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&el('result').hidden&&"
                          "el('state').textContent==='失败'",
                          "stale table evidence survived the real whole-batch digest refusal")
            self.assertEqual(len(self.proofs),1)
            self.choose(self.case_b[0]);self.activate();self.preview(first=False)
        self.assert_pristine(changed=(task,2))

    def test_failed_overview_retires_pending_and_verified_table_without_stealing_editor(self):
        self.seed()
        with self.observe():
            self.opens(self.case_a[0]);self.activate();self.preview(first=True)
            self.b.expect("document.activeElement.id==='sourceBody'","preview starts keyboard-focused")
            self.drop.set();self.poll()
            self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&"
                          "document.activeElement===window.wordTrigger",
                          "overview outage retained verified stale source or abandoned keyboard target")
            self.drop.clear();self.poll()
            self.b.expect("el('sourcePreview').hidden","successful refresh reopened source without explicit click")
            self.pause.set();self.activate();self.held(self.arrived)
            # A newer keyboard intention elsewhere must survive the delayed
            # source check and list outage. Existing Workbench field editor
            # may be hidden while a task is active; use the actual task record
            # and continue with a new unsent instruction, never send it.
            self.b.act("el('new').focus()")
            self.b.expect("document.activeElement.id==='new'","user moved to another control")
            self.drop.set();self.poll()
            self.b.expect("el('sourcePreview').hidden&&document.activeElement.id==='new'&&el('sourceBody').textContent===''",
                          "pending read wasn't retired or focus stolen during outage")
            self.release_preview.set();self.b.spin(.25)
            self.b.expect("el('sourcePreview').hidden&&el('sourceBody').textContent===''&&document.activeElement.id==='new'",
                          "late successful row resurrected after outage")
            self.drop.clear();self.pause.clear();self.poll()
            self.activate();self.preview(first=True)
            self.b.expect("document.activeElement.id==='sourceBody'","explicit retry did not recover keyboard source")
        self.assertEqual(len(self.proofs),3)
        self.assert_pristine()

    def test_same_title_switch_during_delayed_preview_preserves_new_unsent_editor(self):
        self.seed()
        with self.observe():
            self.opens(self.case_a[0]);self.pause.set();self.activate();self.held(self.arrived)
            self.choose(self.case_b[0]);self.activate();self.preview(first=False)
            self.b.act("el('new').click();el('prompt').value='Synthetic unsent';el('prompt').focus();"
                       "el('prompt').setSelectionRange(el('prompt').value.length,el('prompt').value.length)")
            self.b.expect("document.activeElement.id==='prompt'&&selected===null","new actual Workbench draft editor missing")
            type_keys((0x78,))
            self.b.expect("el('prompt').value==='Synthetic unsentx'","new editor did not receive actual key")
            self.release_preview.set();self.b.spin(.25)
            self.b.expect("selected===null&&el('sourcePreview').hidden&&el('sourceBody').textContent===''&&"
                          "document.activeElement.id==='prompt'&&el('prompt').value==='Synthetic unsentx'",
                          "prior same-name task's late response replaced the new task or draft")
            type_keys((0x79,))
            self.b.expect("el('prompt').value==='Synthetic unsentxy'","next actual key lost from new unsent draft")
        self.assertEqual(len(self.proofs),2)
        self.assert_pristine()


if __name__=="__main__":
    private_display()
    suite=defaultTestLoader.loadTestsFromTestCase(WordTableSource)
    result=TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
