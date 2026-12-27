"""Real inline Web chat: explicitly verify one mixed numeric citation in place."""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from threading import Event
from time import monotonic,sleep
from unittest import TestCase,main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from server import Handler
from test_mixed_numeric_xlsx_source import COUNT,material

OPEN="document.querySelector('#linkedTaskList [data-inline-xlsx-open]')"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
DRAFT="之后处理，不要覆盖这条未发送草稿"


class InlineNumericXlsx(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    held=Harness.held
    assert_single_batch=Harness.assert_single_batch

    def seed(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名原件核对"})["id"] for _ in range(2)]
        items,value=material("设备数量",typed=True)
        self.poll();self.choose(a)
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(COUNT)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","actual three original files not staged")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&!!document.querySelector('#linkedTaskList .inline-task-result')","actual batch did not settle")
        task,=[x["task_id"] for x in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
        answer=self.api.request("/api/tasks/"+task)["result"]
        self.assertIn('工作表 "记录"，字段 A13 / 值 B13',answer["text"])
        self.b.expect(OPEN+"?.textContent.includes('记录!B13')","no exact inline workbook citation action")
        return a,b,task,items,value,model

    def draft(self):
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input'));$('prompt').focus();$('prompt').setSelectionRange(4,4)")

    def assert_draft(self):
        self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&document.activeElement===$('prompt')&&$('prompt').selectionStart===4",
                      "late inline source read stole/changed composer draft")

    def test_exact_value_in_chat_preserved_on_same_proof_and_retired_on_damage(self):
        a,b,task,items,value,model=self.seed()
        path="/api/tasks/"+task+"/sources/2/cell"
        original=Handler.reply
        seen=[];arrived=Event();release=Event()
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and "WebKit" in h.headers.get("User-Agent",""):
                seen.append((h.path,status))
                if h.path==path:
                    arrived.set()
                    if not release.wait(15): raise AssertionError("held read not released")
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.assertEqual(seen,[])
                self.b.act(OPEN+".focus()");press_return(self.b.view)
                self.held(arrived)
                self.draft();release.set()
                self.b.expect(VALUE+"?.textContent==="+json.dumps(value)+"&&!"+VALUE+".hidden",
                              "actual exact cited value did not display inside chat")
                self.assert_draft()
                self.b.act("window.originalInlineValue="+VALUE)
                self.poll()
                self.b.expect("window.originalInlineValue==="+VALUE+"&&!"+VALUE+".hidden",
                              "verified unchanged refresh removed original value")
                self.assert_draft()
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"changed synthetic text",task,items[0][0]))
                    db.commit()
                self.poll()
                self.b.expect("!"+OPEN+"&&!"+VALUE+"&&!document.querySelector('#linkedTaskList .inline-task-result')",
                              "inline stale cell survived whole-batch evidence failure")
                self.assert_draft()
            finally: release.set()
        self.assertEqual(seen,[(path,200)])
        model.assert_not_called()

    def test_wrong_value_and_late_read_other_same_title_never_render(self):
        a,b,task,items,value,model=self.seed()
        path="/api/tasks/"+task+"/sources/2/cell"
        original=Handler.reply
        seen=[];arrived=Event();release=Event()
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and "WebKit" in h.headers.get("User-Agent",""):
                seen.append((h.path,status))
                if len(seen)==1:
                    body={**body,"value":"WRONG-CONSTANT"}
                else:
                    arrived.set()
                    if not release.wait(15): raise AssertionError("held source read not released")
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.b.act(OPEN+".click()")
                self.b.expect("!"+VALUE+"||"+VALUE+".hidden","wrong response was exposed")
                self.b.expect("document.querySelector('.inline-xlsx-status')?.textContent.includes('无法核对')",
                              "wrong exact response not rejected")
                self.b.act(OPEN+".click()")
                self.held(arrived)
                self.choose(b);self.draft();release.set()
                self.b.spin(.15)
                self.b.expect("!"+OPEN+"&&!"+VALUE,"late previous conversation source appeared in other chat")
                self.assert_draft();self.choose(a)
                self.b.expect(OPEN+"&&(!"+VALUE+"||"+VALUE+".hidden)","return auto-disclosed previous source read")
            finally: release.set()
        self.assertEqual(seen,[(path,200),(path,200)])
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()


    def test_close_pending_source_keeps_keyboard_and_does_not_reopen(self):
        a,b,task,items,value,model=self.seed()
        path="/api/tasks/"+task+"/sources/2/cell"
        original=Handler.reply
        seen=[];arrived=Event();release=Event()
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and "WebKit" in h.headers.get("User-Agent",""):
                seen.append((h.path,status))
                arrived.set()
                if not release.wait(15): raise AssertionError("held source read not released")
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.b.act(OPEN+".focus()");press_return(self.b.view)
                self.held(arrived)
                # A repeated click while the first explicit read is in flight
                # does not issue a duplicate request.
                self.b.act(OPEN+".click()");self.b.spin(.15)
                self.assertEqual(seen,[(path,200)])
                keypress(self.b,0xff1b)
                self.b.expect("document.querySelector('.inline-xlsx-preview').hidden&&document.activeElement==="+OPEN,
                              "Escape did not cancel source and restore button")
                release.set();self.b.spin(.2)
                self.b.expect("document.querySelector('.inline-xlsx-preview').hidden&&"+VALUE+".hidden&&"+
                              VALUE+".textContent===''", "late canceled source reopened")
            finally: release.set()
        self.assertEqual(seen,[(path,200)])
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="InlineNumericXlsx")
