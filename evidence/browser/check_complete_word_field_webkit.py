"""Ordinary Web chat reopens an explicitly selected complete Word table field."""
from base64 import b64encode
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from server import Handler
from test_attachment_typed_field import book, cols, src, txt
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table

WORD = "#linkedTaskList [data-inline-word-open]"
EXCEL = "#linkedTaskList [data-inline-xlsx-open]"
VALUE = "document.querySelector('#linkedTaskList .inline-xlsx-value')"
DRAFT = "这一条还没有发送。"


def originals(excel):
    if not DOCX_AVAILABLE:
        raise RuntimeError("The synthetic test requires installed python-docx 1.2.0; do not skip acceptance.")
    word = src("轮班.docx", stock_table(
        (("字段", "值"), ("历史批号", "ZX-035"), ("批号", "ZX-035"), ("分组", "H-B")),
        (("字段", "值"), ("舱位", "F-17"), ("责任方", "橙一"), ("责任方", "橙二"))))
    text = txt("批号：TX-01\n舱位：T-24\n分组：H-A\n责任方：青组", name="轮班.txt")
    return (text, word, book(cols(4, "批号", "EX-03"), cols(8, "舱位", "G-22"),
                             cols(11, "责任方", "红组"))) if excel else (text, word)


class CompleteWordWeb(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose

    def exercise(self, *, partial):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        thread = self.api.request(BASE+"/threads", {"title": "合成核对"})["id"]
        items = originals(partial)
        question = ("逐份列出这三份附件中「批号」、「舱位」、「分组」和「责任方」的原文值" if partial
                    else "逐份列出这两份附件中「批号」和「舱位」的原文值")
        seen = []
        reply = Handler.reply
        def observe(h, status, body, html=False):
            if (h.server is self.srv and "WebKit" in h.headers.get("User-Agent", "")
                    and h.command == "POST" and "/sources/" in h.path):
                seen.append((h.path, status, body.get("field")))
            return reply(h, status, body, html)
        self.enterContext(patch.object(Handler, "reply", observe))
        self.poll(); self.choose(thread)
        data = [[name, b64encode(raw).decode()] for name, raw, _ in items]
        self.b.act("(()=>{const p=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(question)+";filePickerThread=active;"
                   "$('chatFilePicker').files=p.files;$('chatFilePicker').dispatchEvent(new Event('change'))})()")
        self.b.expect(f"$('chatFiles').children.length==={len(items)}&&!$('send').disabled", "originals not staged")
        self.b.act("$('send').click()")
        summary = "完整字段 2/4" if partial else "完整字段 2/2"
        self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes("+
                      json.dumps(summary)+")", "genuine report not rendered")
        task, = [t["task_id"] for t in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]]
        path = "/api/tasks/"+task+"/sources/1/row"
        self.assertEqual(seen, [], "merely showing a saved report must not read any source")
        self.b.expect("document.querySelectorAll("+json.dumps(WORD)+").length===2&&"
                      "document.querySelectorAll("+json.dumps(EXCEL)+f").length==={2 if partial else 0}",
                      "complete Word rows not selectable alongside exact Excel cells")
        if partial:
            self.b.expect("[...document.querySelectorAll("+json.dumps(EXCEL)+")].every((b,i)=>"
                          "b.textContent.includes(['批号','舱位'][i])&&b.textContent.includes(['B4','B8'][i]))",
                          "ambiguous or missing field replaced a verified Excel source")
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";window.wordChoices=[...document.querySelectorAll("+
                   json.dumps(WORD)+")]")
        for index, (field, table, row, val) in enumerate((("批号", 1, 3, "ZX-035"), ("舱位", 2, 2, "F-17"))):
            button = f"wordChoices[{index}]"
            self.b.expect(button+".textContent.includes("+json.dumps(field)+")&&"+button+
                          ".textContent.includes("+json.dumps(f"第 {table} 表 / 第 {row} 行")+")",
                          "selected field/location not identified")
            self.b.act(button+".focus()"); press_return(self.b.view)
            text = f"正文第 {table} 张表，第 {row} 行（字段第 1 列 / 值第 2 列）\n字段：{field}\n值：{val}"
            self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==="+json.dumps(text)+
                          "&&document.activeElement==="+VALUE, "verified source missing or inaccurate")
            keypress(self.b, 0xff1b)
            self.b.expect(VALUE+".hidden&&"+VALUE+".textContent===''&&document.activeElement==="+button+
                          "&&$('prompt').value==="+json.dumps(DRAFT), "Escape lost its source trigger or chat draft")
        self.assertEqual(seen, [(path, 200, "批号"), (path, 200, "舱位")])
        model.assert_not_called()

    def test_complete_fields_from_partial_word_and_excel(self):
        self.exercise(partial=True)

    def test_all_fields_complete_word_and_text_without_excel(self):
        self.exercise(partial=False)


if __name__ == "__main__":
    private_display()
    main(defaultTest="CompleteWordWeb")
