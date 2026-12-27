"""Actual ordinary Web conversation: explicit already-verified field cell only."""
from base64 import b64encode
from contextlib import closing
import json
import sqlite3
from unittest import TestCase,main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from server import Handler
from test_mixed_field_value_source import Q,material,TYPED_Q,typed_material

OPEN="document.querySelector('#linkedTaskList [data-inline-xlsx-open]')"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"


class PartialFieldSourceWeb(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll

    def test_explicit_complete_field_in_partial_chat_and_stale_typed_receipt_refusals(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名部分核对"})["id"] for _ in range(2)]
        items=material()
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.poll();self.choose(a)
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(Q)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","real originals not staged")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('完整字段 1/3')",
                      "partial report not available")
        task,=[t["task_id"] for t in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
        path="/api/tasks/"+task+"/sources/2/cell"
        self.b.expect("document.querySelectorAll('#linkedTaskList [data-inline-xlsx-open]').length===1&&"+
                      OPEN+"?.textContent.includes('报价')&&"+OPEN+".textContent.includes('B19')",
                      "already verified complete field has no exact inline source, or missing field gained one")
        seen=[];bad=False
        original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,status))
                if bad and status==200 and body.get("kind")=="xlsx-field-cell":
                    body={**body,"cell_type":"boolean"}
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.assertEqual(seen,[])
            self.b.act(OPEN+".focus()");press_return(self.b.view)
            self.b.expect(VALUE+"?.textContent==='3742.5'&&!"+VALUE+".hidden&&"+
                          "document.querySelector('.inline-xlsx-status').textContent.includes('数值（未格式化）')",
                          "explicit selected original typed field not displayed")
            keypress(self.b,0xff1b)
            self.b.expect(VALUE+".hidden&&document.activeElement==="+OPEN,"close did not restore source button")
            bad=True
            press_return(self.b.view)
            self.b.expect(VALUE+".hidden&&document.querySelector('.inline-xlsx-status').textContent.includes('无法核对')",
                          "same raw value but wrong type was rendered")
            bad=False
            press_return(self.b.view)
            self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==='3742.5'","exact source not restored after rejection")
            self.b.act("$('prompt').value='保留其它草稿';$('prompt').focus()")
            with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                           (b"damaged unselected source",task,items[0][0]))
                db.commit()
            self.poll()
            self.b.expect("!"+OPEN+"&&!"+VALUE+"&&$('prompt').value==='保留其它草稿'&&document.activeElement===$('prompt')",
                          "old value survived whole-batch proof failure or focus was stolen")
        self.assertEqual(seen,[(path,200)]*3)
        self.choose(b);self.b.expect("!"+OPEN+"&&!"+VALUE,"source appeared in different conversation")
        model.assert_not_called()


    def test_complete_report_multiple_explicit_field_choices_keep_original_types(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a=self.api.request(BASE+"/threads",{"title":"完整类型核对"})["id"]
        items=typed_material()
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.poll();self.choose(a)
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(TYPED_Q)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","complete originals not staged")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('完整字段 4/4')&&"+
                      "document.querySelectorAll('#linkedTaskList [data-inline-xlsx-open]').length===4",
                      "complete report did not have four exact field choices")
        seen=[];original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((status,body.get("field"),body.get("cell_type"),body.get("cell")))
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            for field,cell,value,kind,typeLabel in (("就绪","B9","0","boolean","布尔值（0 = FALSE）"),
                                                     ("日期","B13","2026-10-02","date","日期（未格式化）")):
                self.b.act("Array.from(document.querySelectorAll('[data-inline-xlsx-open]')).find(b=>b.textContent.includes("+json.dumps(field)+")).click()")
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==="+json.dumps(value)+"&&"+
                              "document.querySelector('.inline-xlsx-status').textContent.includes("+json.dumps(typeLabel)+")",
                              "selected field was displayed with the wrong original type")
            self.assertEqual(seen,[(200,"就绪","boolean","B9"),(200,"日期","date","B13")])
        model.assert_not_called()

if __name__=="__main__":
    private_display()
    main(defaultTest="PartialFieldSourceWeb")
