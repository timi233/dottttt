"""Real ordinary conversation: discover source field names, never values."""
from base64 import b64encode
import json
from unittest import TestCase,main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_mixed_field_inventory import Q,material,HIDDEN

class MixedInventoryWeb(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    assert_single_batch=Harness.assert_single_batch

    def test_owner_selected_three_originals_discover_physical_fields_only(self):
        self.check_inventory(Q, "共同字段 2 个，部分原件字段 4 个", common_only=False)

    def test_only_names_shared_by_every_selected_original(self):
        self.check_inventory("请只列出这三份附件的共同字段名及出现位置。", "共同字段 2 个 · 共 7 处", common_only=True)

    def check_inventory(self, prompt, heading, *, common_only):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名验收记录"})["id"] for _ in range(2)]
        items=material()
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.poll();self.choose(a)
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(prompt)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","actual three selected originals not staged")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelectorAll('#linkedTaskList li[data-inline-batch]').length===1&&"
                          "document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes("+json.dumps(heading)+")",
                          "actual new field discovery did not produce a grounded label-only report")
            task,=[t["task_id"] for t in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            self.assertEqual([r for r in traffic if r[0]=="POST"],
                             [("POST",BASE+"/threads/"+a+"/attachment-batches",201),
                              *(("POST",path+"/files",200) for _ in range(3))])
        text=self.api.request(path)["result"]["text"]
        self.assertIn("「设备型号」 · 3/3 份附件 · 4 处",text)
        if common_only:
            for excluded in ("纸质备注", "负责区域", "库存数量", "是否关闭"):
                self.assertNotIn(excluded,text)
        for secret in HIDDEN:self.assertNotIn(secret,text)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent==="+json.dumps(text),
                      "visible label inventory differed from revalidated report")
        self.choose(b);self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')","inventory entered another same-title chat")
        self.choose(a);self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent==="+json.dumps(text),
                                   "return lost original inventory")
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()

if __name__=="__main__":
    private_display()
    main(defaultTest="MixedInventoryWeb")
