"""Three-file duration receipts expose only the actual cited cell, on explicit request."""
from base64 import b64encode
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_inline_numeric_xlsx_webkit import OPEN, VALUE
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_lead_time import Q
from test_attachment_typed_field import book, cols, txt, word

WORK = "el('sources').querySelector('[aria-label=\"核对引用值：附件 3 · 项目!B9\"]')"


class DurationSource(TestCase):
    setUp, choose, poll, observe = Harness.setUp, Harness.choose, Harness.poll, Harness.observe

    def stage(self, last="7 工作日"):
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no model transport")))
        thread = self.api.request(BASE+"/threads", {"title":"交期核对"})["id"]
        items = (txt("交货周期：12工作日", "甲.txt"), word("交货周期：7个工作日", name="乙.docx"),
                 book(cols(8, "旧周期", last), cols(9, "交货周期", last)))
        self.poll()
        self.choose(thread)
        wires = json.dumps([[n,b64encode(raw).decode()] for n,raw,_ in items])
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+wires+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(Q)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled", "three files not staged")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&!!document.querySelector('#linkedTaskList .inline-task-result')","no result")
        task, = [t["task_id"] for t in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]]
        result = self.api.request("/api/tasks/"+task)["result"]
        self.assertEqual(result["files"], [{"filename":n,"sha256":h} for n,_,h in items])
        return task, result["text"]

    def open_workbench(self, task):
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
        self.b.expect(f"selected==='{task}'&&!el('result').hidden&&el('sources').children.length===3",
                      "workbench did not render exact complete batch")
        self.b.act("el('hashes').open=true")

    def verify(self, workbench):
        with self.observe() as traffic:
            task, body = self.stage()
            self.assertIn('字段 A9 / 值 B9：「交货周期」 = "7 工作日"',body)
            if workbench:
                self.open_workbench(task)
            trigger = WORK if workbench else OPEN
            value = "el('sourceBody')" if workbench else VALUE
            self.b.expect("!!("+trigger+")", "missing duration citation button for 项目!B9")
            reads = lambda: [(m,p,s) for m,p,s in traffic if "/sources/" in p]
            self.assertEqual(reads(), [])
            self.b.act(trigger+".focus()")
            press_return(self.b.view)
            self.b.expect(value+".textContent==='7 工作日'&&!"+value+".hidden", "did not show exact B9")
            self.assertEqual(reads(), [("POST","/api/tasks/"+task+"/sources/2/cell",200)])

    def test_cited_cell_in_chat(self):
        self.verify(False)

    def test_cited_cell_in_workbench(self):
        self.verify(True)

    def test_mixed_calendar_basis_hides_both_shortcuts(self):
        with self.observe() as traffic:
            task, body = self.stage("7 自然日")
            self.assertIn("未比较数值",body)
            self.assertNotIn("12工作日",body)
            self.b.expect("!("+OPEN+")", "unexpected inline duration citation")
            self.open_workbench(task)
            self.b.expect("!("+WORK+")", "unexpected workbench duration citation")
            self.assertFalse(any("/sources/" in p for _,p,_ in traffic))


if __name__ == "__main__":
    private_display()
    main(defaultTest="DurationSource")
