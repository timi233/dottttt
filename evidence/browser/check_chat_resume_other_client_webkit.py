"""A second local client completes a collecting batch before this tab submits.

Actual private WebKit plus the ordinary HTTP/SQLite service. Synthetic data,
no model invocation or external endpoint.
"""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src
from server import Handler


class ChatResumeOtherClient(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    files = tuple(src(f"合成{n}.txt",f"负责人：苔青\n序号：{n}".encode()) for n in range(1,4))
    question = "这三份附件的「负责人」是什么？"

    def prepare(self):
        a,b = [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        self.srv.assistant.store.append(a,"user","这是另一件事之前的对话")
        request_id="a"*32
        registration={"request_id":request_id,"instruction":self.question,"expected":3,
                      "files":[{"filename":n,"sha256":h} for n,_,h in self.files]}
        task=self.api.request(BASE+"/threads/"+a+"/attachment-batches",registration,source_preview=True)["batch_id"]
        self.upload(task,request_id,0)
        self.poll()
        self.choose(a)
        selector='[data-continue-batch="'+task+'"]'
        self.b.expect("document.querySelector("+json.dumps(selector)+")","original incomplete task not loaded")
        self.b.act("document.querySelector("+json.dumps(selector)+").click()")
        rest=[[n,b64encode(raw).decode()] for n,raw,_ in self.files[1:]]
        self.b.act("(()=>{const pick=new DataTransfer();for(const [n,s] of "+json.dumps(rest)+
                   "){pick.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "resumePicker=resumeDraft;$('chatResumePicker').files=pick.files;"
                   "$('chatResumePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("!$('chatResumeFiles').hidden&&!$('chatResumeSubmit').disabled&&$('chatResumeCount').textContent.includes('本页已核对 2 份')",
                      "this tab has prepared the exact original missing files, but has not sent them")
        return a,b,task,request_id

    def upload(self,task,request_id,i):
        n,raw,_=self.files[i]
        self.api.request("/api/tasks/"+task+"/files",{"event_id":f"{request_id}:{i}",
                                                       "filename":n,"data":b64encode(raw).decode()})

    def finish_elsewhere(self,task,request_id):
        for i in (1,2):
            self.upload(task,request_id,i)
        end=monotonic()+5
        while monotonic()<end:
            if self.api.request("/api/tasks/"+task)["state"]=="complete":return
            sleep(.025)
        self.fail("second local client did not complete genuine task")

    def scenario(self, *, reading_draft):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b,task,request_id=self.prepare()
        path="/api/tasks/"+task
        posts=[]
        changed=[True]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="POST":posts.append(handler.path)
                if (handler.command=="GET" and handler.path==path and changed[0]
                        and body.get("state")=="complete"):
                    # A forged/mismatched source receipt, while the original
                    # actual database and genuine result are unchanged.
                    files=[dict(row) for row in body["files"]]
                    files[-1]["event_id"]="b"*32+":2"
                    body={**body,"files":files}
            return original(handler,status,body,html)
        draft="  与附件无关的下一条草稿  \n"
        with patch.object(Handler,"reply",reply):
            self.b.act("$('prompt').value="+json.dumps(draft)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));")
            if reading_draft:
                self.b.act("$('prompt').focus();$('prompt').setSelectionRange(4,4)")
            else:
                self.b.act("$('chatResumeSubmit').focus()")
            self.finish_elsewhere(task,request_id)
            self.poll()
            self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')&&"
                          "!$('chatResumeFiles').hidden&&resumeDraft.parts.length===2",
                          "mismatched receipt must not silently retire staged recovery")
            self.assertEqual(posts,[])
            changed[0]=False
            self.poll()
            self.b.expect("$('chatResumeFiles').hidden&&resumeDraft===null&&$('chatResumePicker').files.length===0&&"
                          "$('chatResumeCount').textContent===''&&$('prompt').value==="+json.dumps(draft)+"&&"+
                          "document.querySelectorAll('#linkedTaskList li[data-inline-batch]').length===1&&"
                          "document.querySelector('#linkedTaskList .inline-task-result').textContent.includes('苔青')",
                          "verified full original receipts leave a false pending recovery in the chat")
            if reading_draft:
                self.b.expect("document.activeElement===$('prompt')&&$('prompt').selectionStart===4",
                              "another client's completion moved the user's independent editor")
            else:
                self.b.expect("document.activeElement===document.querySelector('#linkedTaskList .inline-task-result')",
                              "retiring the focused panel did not focus its own completed card")
            self.choose(b)
            self.b.expect("$('chatResumeFiles').hidden&&$('linkedTaskTray').hidden&&!$('prompt').value",
                          "other same-title chat inherited original task or draft")
            self.choose(a)
            self.b.expect("$('chatResumeFiles').hidden&&$('prompt').value==="+json.dumps(draft),
                          "original independent draft did not survive the round trip")
            self.assertEqual(posts,[])
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT id FROM workbench_tasks").fetchall(),[(task,)])
            self.assertEqual(db.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq",(task,)).fetchall(),
                             [(n,raw) for n,raw,_ in self.files])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone(),(1,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_task_alerts").fetchone(),(1,))
        self.assertEqual(len(self.srv.assistant.store.history(a)),1)
        self.assertEqual(self.srv.assistant.store.history(b),[])
        model.assert_not_called()

    def test_verified_other_client_completion_keeps_current_editor(self):
        self.scenario(reading_draft=True)

    def test_verified_other_client_completion_retires_focused_chooser_to_exact_result(self):
        self.scenario(reading_draft=False)

    def test_this_client_lost_final_receipt_still_reconciles_without_replay(self):
        a,b,task,request_id=self.prepare()
        path="/api/tasks/"+task
        posts=[]
        exact=[False]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="POST":
                    posts.append(handler.path)
                    if handler.path==path+"/files" and len(posts)==2:
                        status,body=503,{"error":"synthetic lost final receipt"}
                elif handler.command=="GET" and handler.path==path and not exact[0] and body.get("state")=="complete":
                    status,body=503,{"error":"synthetic exact status outage"}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act("$('chatResumeSubmit').click()")
            self.b.expect("!sending&&!$('chatResumeFiles').hidden&&$('chatResumeStatus').textContent.includes('暂未确认')",
                          "last lost receipt wasn't kept explicitly unconfirmed")
            end=monotonic()+5
            while monotonic()<end and self.api.request(path)["state"]!="complete":sleep(.025)
            self.assertEqual(self.api.request(path)["state"],"complete")
            self.assertEqual(posts,[path+"/files"]*2)
            exact[0]=True
            self.poll()
            self.b.expect("$('chatResumeFiles').hidden&&resumeDraft===null&&document.querySelector('#linkedTaskList .inline-task-result')",
                          "verified original last receipt did not retire the old chooser")
            self.assertEqual(posts,[path+"/files"]*2)
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"][0]["task_id"],task)
            self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ChatResumeOtherClient",verbosity=2)
