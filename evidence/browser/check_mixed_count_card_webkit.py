"""Actual first-party composer, File objects, owner receipt and displayed mixed count."""
from base64 import b64encode
from hashlib import sha256
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_mixed_count_total import Q, material


class MixedCountCard(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    observe = Harness.observe
    poll = Harness.poll
    assert_single_batch = Harness.assert_single_batch

    def test_exact_three_staged_originals_one_answer_in_original_conversation(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("local only")))
        a,b = [self.api.request(BASE+"/threads", {"title":"库房点数"})["id"] for _ in range(2)]
        items = tuple((n,raw,sha256(raw).hexdigest()) for n,raw in material())
        wires = [[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.poll()
        self.choose(a)
        self.b.act("(()=>{const t=new DataTransfer();for(const [n,s] of "+json.dumps(wires)+
                   "){t.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "filePickerThread=active;$('chatFilePicker').files=t.files;"
                   "$('chatFilePicker').dispatchEvent(new Event('change'));"
                   "$('prompt').value="+json.dumps(Q)+";$('prompt').dispatchEvent(new Event('input'));})()")
        self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","real three-slot composer incomplete")
        with self.observe() as records:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('合计：1,048')",
                          "the user did not receive the three-file sum in chat")
            task, = [t["task_id"] for t in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            self.assertEqual([r for r in records if r[0]=="POST"],[("POST",BASE+"/threads/"+a+"/attachment-batches",201),
                             *(("POST",path+"/files",200) for _ in range(3))])
        expected=self.api.request(path)["result"]["text"]
        for loc in ("第 3 行","正文第 2 段","字段 A11 / 值 B11"):
            self.assertIn(loc,expected)
        self.assertNotIn("字段 A6 / 值 B6",expected)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent==="+json.dumps(expected),
                      "visible proof differs from saved result")
        self.choose(b)
        self.b.expect("!document.querySelector('#linkedTaskList .inline-task-result')","cross-thread report")
        self.choose(a)
        self.b.expect("document.querySelector('#linkedTaskList .inline-task-result')?.textContent==="+json.dumps(expected),
                      "returning to original thread lost the count")
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="MixedCountCard")
