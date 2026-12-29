"""Real ordinary conversation sends three originals and displays exact multi-field raw values."""
from base64 import b64encode
import json
from unittest import TestCase,main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_mixed_field_values import Q,material

class MixedFieldValuesWeb(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    assert_single_batch=Harness.assert_single_batch

    def test_real_three_file_field_listing_one_result_in_origin_chat(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名仓库原文核对"})["id"] for _ in range(2)]
        items=material()
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.poll();self.choose(a)
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(Q.replace("附件中","附件里的"))+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","three actual files not staged")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelectorAll('#linkedTaskList li[data-inline-batch]').length===1&&"
                          "document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('完整字段 3/3')",
                          "ordinary three-file chat did not display requested raw typed field list")
            task,=[t["task_id"] for t in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            self.assertEqual([r for r in traffic if r[0]=="POST"],
                             [("POST",BASE+"/threads/"+a+"/attachment-batches",201),
                              *(("POST",path+"/files",200) for _ in range(3))])
        text=self.api.request(path)["result"]["text"]
        self.assertIn('字段 A12 / 值 B12："917"〔原文类型：数值（未格式化）〕',text)
        self.assertIn('第 4 行："000915"〔原文类型：文本〕',text)
        self.assertNotIn("MDL-711",text)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent==="+json.dumps(text),
                      "render did not match persisted proof")
        self.choose(b);self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')","report entered same-title other conversation")
        self.choose(a);self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent==="+json.dumps(text),
                                   "return lost exact report")
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()


    def test_partial_report_labels_incomplete_request_and_hides_every_unproved_value(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("local only")))
        thread=self.api.request(BASE+"/threads",{"title":"部分缺项核对"})["id"]
        rows=material(missing=True,duplicate=True)
        self.poll();self.choose(thread)
        raws=[[n,b64encode(raw).decode()] for n,raw,_ in rows]
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(raws)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(Q.replace("附件中","附件中的"))+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","three actual partial originals not staged")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&document.querySelector('#linkedTaskList [data-inline-batch] small')?.textContent==='部分核对'&&"+
                      "document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('完整字段 1/3')",
                      "partial listing appeared as all requested fields completed")
        task,=[t["task_id"] for t in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]]
        text=self.api.request("/api/tasks/"+task)["result"]["text"]
        for hidden in ("MDL-712","MDL-714","MDL-716","MDL-729","000915","000916","917"):
            self.assertNotIn(hidden,text)
        self.assertIn("3742.5",text)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent==="+json.dumps(text),
                      "partial chat text differed from revalidated report")
        # The same task reached from its ordinary Workbench page must also
        # describe the request as partially checked, not wholly completed.
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
        self.b.expect(f"selected==='{task}'&&el('state').textContent==='部分核对'&&"+
                      "el('result').textContent==="+json.dumps(text),
                      "Workbench status incorrectly claimed completed fields")
        model.assert_not_called()

if __name__=="__main__":
    private_display()
    main(defaultTest="MixedFieldValuesWeb")
