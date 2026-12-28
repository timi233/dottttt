"""Ordinary Web submit, complete and missing single-field reports and source."""
from base64 import b64encode
import json
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from test_mixed_single_field_values import CELL_VALUE, FIELD, Q, PICK, TEXT_VALUE, WORD_VALUE, material
from test_attachment_typed_field import book, cols

OPEN = "document.querySelector('#linkedTaskList [data-inline-xlsx-open]')"
VALUE = "document.querySelector('#linkedTaskList .inline-xlsx-value')"
RESULT = "document.querySelector('#linkedTaskList .inline-task-result')"


class SingleFieldWeb(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    observe = Harness.observe

    def submit(self, thread, originals, question=Q):
        self.poll()
        self.choose(thread)
        data = [[name, b64encode(raw).decode()] for name,raw,_ in originals]
        self.b.act("(()=>{const files=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){files.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "$('prompt').value="+json.dumps(question)+";filePickerThread=active;"
                   "$('chatFilePicker').files=files.files;$('chatFilePicker').dispatchEvent(new Event('change'))})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","three actual originals not staged")
        with self.observe() as calls:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&"+RESULT,"ordinary report did not finish")
        task, = [x["task_id"] for x in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]]
        path = "/api/tasks/"+task
        self.assertEqual([(m,url,n) for m,url,n in calls if m=="POST"],
                         [("POST", BASE+"/threads/"+thread+"/attachment-batches", 201)] +
                         [("POST", path+"/files", 200)]*3)
        return path

    def test_registration_receipt_distinguishes_zero_and_partial_field_outcomes(self):
        from test_native_multifile_receipt import field_status_case
        from test_attachment_typed_field import src
        with patch("server.ask_model",side_effect=AssertionError("offline only")) as model:
            for mode, coverage, expected in (
                ("no-field","0/1","没有字段完成全批核对"),
                ("some-fields","1/2","仅部分字段完成全批核对"),
            ):
                with self.subTest(mode=mode):
                    thread=self.api.request(BASE+"/threads",{"title":"普通登记清单"})["id"]
                    items,question=field_status_case(mode)
                    path=self.submit(thread,[src(n,raw) for n,raw in items],question)
                    self.b.expect(RESULT+".textContent.includes("+json.dumps("完整字段 "+coverage)+")","unexpected result")
                    root="document.querySelector('#linkedTaskList [data-inline-receipt]')"
                    with self.observe() as traffic:
                        self.b.act(root+".querySelector('summary').click()")
                        self.b.expect(root+".open&&"+root+".querySelectorAll('li').length===3","receipt missing")
                        self.b.expect(root+".innerText.includes("+json.dumps(expected)+")","incorrect verified field disposition")
                        self.b.expect(json.dumps(["R-72","R-73","R-74","Do-not-show-T72","Do-not-show-W73"])+
                                      ".every(v=>!"+root+".innerText.includes(v))","metadata exposed content")
                    self.assertFalse(any(method=="POST" or "/sources/" in url for method,url,_ in traffic))
            model.assert_not_called()

    def test_complete_and_missing_single_field_truthful_visible_card_and_explicit_source(self):
        with patch("server.ask_model",side_effect=AssertionError("offline only")) as model:
            a,b=[self.api.request(BASE+"/threads",{"title":"相同原件核对"})["id"] for _ in range(2)]
            rows=material()
            path=self.submit(a,rows)
            self.b.expect(RESULT+".textContent.includes('完整字段 1/1')&&"+
                          "document.querySelectorAll('#linkedTaskList [data-inline-xlsx-open]').length===1&&"+
                          OPEN+".textContent.includes("+json.dumps(FIELD)+")&&"+OPEN+".textContent.includes('B14')",
                          "exact one-field report has no source control")
            with self.observe() as calls:
                self.b.act(OPEN+".click()")
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==="+json.dumps(CELL_VALUE)+
                              "&&document.querySelector('.inline-xlsx-status').textContent.includes('数值（未格式化）')",
                              "selected original number or type not displayed")
            self.assertEqual([(m,url,n) for m,url,n in calls if m=="POST"],[("POST",path+"/sources/2/cell",200)])
            path=self.submit(b,(*rows[:2],book(cols(14,"旧装箱数量",CELL_VALUE))))
            self.b.expect(RESULT+".textContent.includes('完整字段 0/1')&&"+
                          "document.querySelector('#linkedTaskList li[data-inline-batch] small').textContent==='未完成字段核对'&&"+
                          "!"+OPEN+"&&"+json.dumps([TEXT_VALUE,WORD_VALUE,CELL_VALUE])+".every(v=>!"+RESULT+".textContent.includes(v))",
                          "missing field was rendered as done, exposed partial value or got source control")
            self.assertEqual(self.api.task(path.rsplit("/",1)[-1])["state"],"complete")
            model.assert_not_called()


if __name__ == "__main__":
    import unittest
    from evidence.browser.measure_offline_first_turn_webkit import private_display
    private_display()
    unittest.main()
