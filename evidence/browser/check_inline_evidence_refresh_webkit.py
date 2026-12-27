"""Actual inline three-file task result, exact revalidation, and fail-closed UI.

Synthetic private WebKit, HTTP, SQLite. No real model, external files, or
new writes during the refresh and simulated restored-metadata corruption.
"""
from base64 import b64encode
from contextlib import closing, contextmanager
import json
import sqlite3
from threading import Event
from time import monotonic
from unittest import TestCase, TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler
from test_attachment_typed_field import book, cols, src, typed_row, word
from test_proposal_http import request


FIELD_TEXT = "三份附件的「负责人」都是谁？"
MIXED_TEXT = "请核对这些交接原件并说明共同内容"
DRAFT = "还没有发送的另一条草稿"


class InlineEvidenceRefresh(TestCase):
    setUp = DashboardPollWebKit.setUp
    held = DashboardPollWebKit.held

    @contextmanager
    def observe(self, task=None, *, drop=None, held=None, release=None):
        traffic = []
        original = Handler.reply

        def reply(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                traffic.append((handler.command, handler.path, status))
                if task and handler.command == "GET" and handler.path == "/api/tasks/" + task:
                    if drop is not None and drop.is_set():
                        status, body = 503, {"error": "synthetic exact-task read outage"}
                    if held is not None and not held.is_set():
                        held.set()
                        if not release.wait(15):
                            raise AssertionError("held original result response was not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", reply):
            try:
                yield traffic
            finally:
                if release is not None:
                    release.set()

    def choose(self, ident):
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{ident}\"]').click()")
        self.b.expect(f"active==='{ident}'&&!sending", "did not enter exact same-title conversation")

    def poll(self):
        self.b.act("window.pollFinished=false;window.testPoll().then(()=>window.pollFinished=true)")
        self.b.expect("window.pollFinished===true", "ordinary overview callback did not settle")

    def create_batch(self, *, mixed=False):
        a, b = [self.api.request(BASE+"/threads", {"title":"同名交接会话"})["id"] for _ in range(2)]
        if mixed:
            # Exact typed XLSX text target and unrelated numeric / bool cells;
            # the ordinary Web path must still withhold an open mixed question.
            items = (src("交接.txt", "交接编号：北-31\r\n".encode()), word("说明：旧", "", "交接编号：北-31"),
                     book(cols(7, "交接编号", "北-31"), typed_row(9, "数量", "n", "1"),
                          typed_row(11, "已确认", "b", "1")))
            question = MIXED_TEXT
        else:
            items = tuple(src(name, content.encode()) for name, content in (
                ("同名.txt", "状态：待核对\n负责人：苔青"),
                ("同名.txt", "编号：41\n负责人：苔青"),
                ("最后.log", "负责人：苔青\n备注：全部附件")))
            question = FIELD_TEXT
        self.poll()
        self.b.expect("state.threads.length===2", "two real conversation rows not loaded")
        self.choose(a)
        raws = [[name, b64encode(raw).decode()] for name,raw,_ in items]
        with self.observe() as traffic:
            # The fixture supplies the OS picker's actual File objects; the
            # stock change handler, freeze, POST, SQLite and render all run.
            self.b.act("(()=>{const pick=new DataTransfer();for(const [name,s] of " + json.dumps(raws) +
                       "){pick.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],name))}"
                       "$('prompt').value=" + json.dumps(question) + ";filePickerThread=active;"
                       "$('chatFilePicker').files=pick.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
            self.b.expect("document.querySelectorAll('#chatFiles li').length===3&&!$('send').disabled",
                          "three files not staged in one real batch")
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelectorAll('#linkedTaskList li[data-inline-batch]').length===1&&"
                          "document.querySelector('#linkedTaskList .inline-task-result')",
                          "one real three-file task did not settle in the original conversation")
            links = self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links), 1)
            task = links[0]["task_id"]
            path = "/api/tasks/" + task
            self.assertEqual([(method,url,status) for method,url,status in traffic if method=="POST"],
                             [("POST", BASE+"/threads/"+a+"/attachment-batches", 201),
                              *(("POST",path+"/files",200) for _ in range(3))])
        result = self.api.request(path)
        self.assertEqual(result["state"], "complete")
        self.assertEqual(result["result"]["files"], [{"filename":n,"sha256":digest} for n,_,digest in items])
        self.assertEqual(result["result"]["mode"], "attachment-withheld" if mixed else "literal-fields")
        if mixed:
            self.assertNotIn("北-31", result["result"]["text"])
        else:
            self.assertIn("负责人：苔青", result["result"]["text"])
            for slot in (1,2,3):
                self.assertIn("附件 " + str(slot), result["result"]["text"])
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent===" +
                      json.dumps(result["result"]["text"]), "card didn't match genuine saved result")
        self.b.act("$('prompt').value=" + json.dumps(DRAFT) + ";$('prompt').focus();$('prompt').setSelectionRange(3,3)")
        return a, b, task, items

    def assert_unchanged_draft(self):
        self.b.expect("document.activeElement.id==='prompt'&&$('prompt').value===" + json.dumps(DRAFT) +
                      "&&$('prompt').selectionStart===3", "scoped result verification moved cursor or edited current draft")

    def assert_single_batch(self, a, b, task, items):
        self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"], [])
        self.assertEqual(self.srv.assistant.store.history(a), [])
        self.assertEqual(self.srv.assistant.store.history(b), [])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT id FROM workbench_tasks").fetchall(), [(task,)])
            self.assertEqual(db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",
                                        (task,)).fetchall(), [(name, raw) for name,raw,_ in items])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_task_alerts").fetchone(), (1,))

    def corrupted(self, *, mixed):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        a,b,task,items = self.create_batch(mixed=mixed)
        path = "/api/tasks/" + task
        # Ordinary periodic update must preserve the same node when genuine
        # evidence is unchanged, then retire it if the sources no longer bind.
        self.b.act("window.oldResult=document.querySelector('#linkedTaskList .inline-task-result')")
        with self.observe(task) as traffic:
            self.poll()
            self.b.expect("window.oldResult===document.querySelector('#linkedTaskList .inline-task-result')",
                          "unchanged task result node was unnecessarily replaced")
            self.assert_unchanged_draft()
            with closing(sqlite3.connect(self.srv.workbench.db_path)) as db, db:
                db.execute("UPDATE files SET digest=? WHERE batch_id=? AND seq=(SELECT MAX(seq) FROM files WHERE batch_id=?)",
                           ("0"*64,task,task))
            exact = self.api.request(path)
            self.assertEqual(exact["state"], "failed")
            self.assertEqual(request(self.srv.server_port,path+"/result.md")[0],409)
            self.poll()
            self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')&&"
                          "document.querySelector('#linkedTaskList').textContent.includes('保存的结果与来源无法核对')&&"
                          "document.querySelector('#linkedTaskList').textContent.includes('未完成')",
                          "current chat retained terminal evidence after exact Workbench refused it")
            self.assert_unchanged_draft()
            self.assertTrue(any(method=="GET" and url==path for method,url,_ in traffic))
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        self.choose(b)
        self.b.expect("$('linkedTaskTray').hidden&&!$('prompt').value",
                      "same-name different conversation inherited the result or draft")
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()

    def test_literal_three_file_result_retires_after_source_digest_damage(self):
        self.corrupted(mixed=False)

    def test_mixed_three_file_withheld_card_retires_after_source_digest_damage(self):
        self.corrupted(mixed=True)

    def test_exact_read_failure_clears_old_result_and_can_recover_without_reupload(self):
        a,b,task,items = self.create_batch()
        drop = Event()
        drop.set()
        with self.observe(task, drop=drop) as traffic:
            self.poll()
            self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')&&"
                          "document.querySelector('#linkedTaskList').textContent.includes('结果暂未核对')",
                          "failed exact revalidation still presented cached evidence")
            self.assert_unchanged_draft()
            drop.clear()
            self.poll()
            self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('负责人：苔青')",
                          "same exact task did not recover on normal subsequent read")
            self.assert_unchanged_draft()
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        self.assert_single_batch(a,b,task,items)


    def test_late_valid_response_never_enters_same_title_other_chat(self):
        a,b,task,items = self.create_batch()
        ready, release = Event(), Event()
        with self.observe(task, held=ready, release=release) as traffic:
            self.poll()
            self.held(ready)  # The real exact terminal response is already computed.
            self.choose(b)
            self.b.act("$('prompt').value='保留另一会话草稿';$('prompt').focus()")
            self.b.expect("$('linkedTaskTray').hidden", "other same-title chat carried old task")
            release.set()
            self.b.spin(.3)
            self.b.expect(f"active==='{b}'&&$('linkedTaskTray').hidden&&$('prompt').value==='保留另一会话草稿'",
                          "late exact response entered wrong conversation")
            self.assertEqual(sum(method=="GET" and url=="/api/tasks/"+task for method,url,_ in traffic),1)
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        self.choose(a)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('负责人：苔青')&&"
                      "$('prompt').value===" + json.dumps(DRAFT), "return did not revalidate exact original batch and its draft")
        self.assert_single_batch(a,b,task,items)

    def test_lost_link_projection_does_not_keep_old_terminal_result(self):
        a,b,task,items = self.create_batch()
        changed, calls = Event(), []
        old = Handler.reply
        link = BASE+"/threads/"+a+"/task-links"
        def reply(handler, status, body, html=False):
            if handler.server is self.srv and handler.path==link and handler.command=="GET":
                calls.append(handler.command)
                if not changed.is_set():
                    status, body = 503, {"error":"synthetic selected-thread link outage"}
            return old(handler,status,body,html)

        with patch.object(Handler,"reply",reply), self.observe(task) as traffic:
            self.poll()
            self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')&&"
                          "document.querySelector('#linkedTaskList').textContent.includes('结果暂未核对')",
                          "unreachable exact task-link projection retained previous proof")
            self.assert_unchanged_draft()
            self.assertFalse(any(method=="GET" and url=="/api/tasks/"+task for method,url,_ in traffic))
            changed.set()
            self.poll()
            self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('负责人：苔青')",
                          "normal later selected-thread link read did not recover")
            self.assertEqual(calls,["GET","GET"])
            self.assertFalse(any(method=="POST" for method,_,_ in traffic))
        self.assert_single_batch(a,b,task,items)


if __name__ == "__main__":
    private_display()
    suite=TestSuite(InlineEvidenceRefresh(name) for name in InlineEvidenceRefresh.__dict__ if name.startswith("test_"))
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
