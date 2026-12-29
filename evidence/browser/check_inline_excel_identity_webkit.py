"""Two same-name Excel originals at the same address must be distinct in ordinary chat."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import book, typed_row, word


class InlineExcelIdentity(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose
    observe = Harness.observe
    pick = MixedFieldComposer.pick

    def run_case(self, question):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        tid = self.api.request(BASE+"/threads", {"title":"交接与两本盘点清单"})["id"]
        self.poll(); self.choose(tid)
        items = (word("设备数量：4"), book(typed_row(7,"设备数量","n","12")), book(typed_row(7,"设备数量","n","681")))
        self.assertEqual(items[1][0], items[2][0])
        self.assertNotEqual(items[1][2], items[2][2])
        self.pick(items)
        self.b.act("$('prompt').value="+json.dumps(question)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled", "three chosen originals staged")
        self.b.act("$('send').click()")
        buttons = "Array.from(document.querySelectorAll('#linkedTaskList [data-inline-xlsx-open]'))"
        self.b.expect("!sending&&"+buttons+".length===2", "two verified Excel citations in one mixed Word/Excel report")
        task, = [r["task_id"] for r in self.api.request(BASE+"/threads/"+tid+"/task-links")["tasks"]]
        path = "/api/tasks/"+task
        before = self.api.request(path)
        self.b.act("$('prompt').value='不发送的草稿';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            # Sighted users see innerText, not aria-label. The sheet, address,
            # field and basename all coincide in this pair of workbook versions.
            self.b.expect(buttons+".every((b,i)=>b.innerText.includes('附件 '+(i+2)+' · ')&&"
                          "b.innerText.includes('项目!B7')&&b.innerText===b.getAttribute('aria-label'))",
                          "visible source choices must distinguish workbook slots at the same sheet and cell")
            # Choose in reverse order by visible identity, never DOM order.
            for slot, literal in ((3,"681"),(2,"12")):
                self.b.act(buttons+".find(b=>b.innerText.includes("+json.dumps("附件 "+str(slot)+" · ")+")).click()")
                status = "document.querySelector('#linkedTaskList .inline-xlsx-status').innerText"
                self.b.expect("document.querySelector('#linkedTaskList .inline-xlsx-value').innerText==="+json.dumps(literal)+
                              "&&"+status+".includes("+json.dumps(f"附件 {slot}「{items[slot-1][0]}」")+")&&"+
                              status+".includes('项目!B7')&&$('prompt').value==='不发送的草稿'",
                              "receipt must identify the exact selected original, location, and value")
            self.assertEqual([r for r in traffic if r[0]=="POST"],
                             [("POST",path+"/sources/2/cell",200),("POST",path+"/sources/1/cell",200)])
        self.assertEqual(self.api.request(path),before)
        model.assert_not_called()

    def test_typed_field(self):
        self.run_case("逐份列出这三份附件中「设备数量」的原文值")

    def test_numeric_total(self):
        self.run_case("这三份附件的设备数量合计是多少？")


if __name__ == "__main__":
    private_display()
    main(defaultTest="InlineExcelIdentity", verbosity=2)
