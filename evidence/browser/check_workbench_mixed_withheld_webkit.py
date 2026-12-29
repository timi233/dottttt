"""A withheld mixed-file filter is not an empty match list; the suggested new question is executable."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import txt, word, book, cols
from test_word_table_source_preview import WordTableSourcePreview as Http


class MixedWithheld(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe
    poll = Harness.poll
    choose = Harness.choose
    pick = MixedFieldComposer.pick
    call = Http.call
    start = Http.start

    def test_workbench_status_and_manual_new_local_value_question(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        port=self.srv.server_port
        values=["留样乙","暂存甲","待检丙"]
        rows=(txt("库位：甲\n验收状态："+values[0]),word("验收状态："+values[1]),book(cols(7,"验收状态",values[2])))
        # A negative predicate is not an exact-equality report. Do not change the disposition.
        old,owner,withheld=self.start(port,rows,prompt="请从送检记录中筛出不是停用状态的原件")
        self.assertEqual(withheld["mode"],"attachment-withheld")
        tid=old.rsplit("/",1)[-1]
        missing="未给出结论"
        with self.observe() as traffic:
            self.b.navigate(f"http://127.0.0.1:{port}/#task={tid}")
            self.b.expect("el('hint').textContent==='附件问答 · 未给出结论'&&!el('withheldNote').hidden&&"
                          "el('result').hidden&&el('sourcePreview').hidden","real withheld receipt not displayed")
            self.b.expect("el('state').textContent==="+json.dumps(missing)+"&&"
                          f"document.querySelector('#list [data-task-id=\"{tid}\"] button').textContent.startsWith("
                          +json.dumps(missing+" · ")+")","the withheld filter looks completed in the task list or detail")
            self.b.expect("!el('mixedWithheldNextStep').hidden&&el('withheldNextStep').hidden&&"
                          "['返回个人助理','重新选择','原文值','不等于没有匹配项'].every("
                          "s=>el('mixedWithheldNextStep').innerText.includes(s))&&"
                          "el('mixedWithheldNextStep').querySelectorAll('button,a,input').length===0&&"
                          +json.dumps(values)+".every(v=>!document.body.innerText.includes(v))",
                          "no usable mixed-file instructions, or original values exposed")
            self.b.act("document.title=JSON.stringify(el('mixedWithheldNextStep').querySelector('strong').textContent)")
            self.b.spin(.1)
            example=json.loads(self.b._title(self.b.view).decode())
            self.b.act("document.querySelector('a[href=\"/assistant\"]').click()")
            self.b.expect("typeof window.testPoll==='function'&&document.querySelector('#send')","existing assistant link failed")
            self.poll()
            self.choose(owner)
            self.pick(rows)
            self.b.act("$('prompt').value="+json.dumps(example)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect("$('chatFiles').children.length===3&&!$('send').disabled","not ready for deliberate new question")
        self.assertFalse([p for m,p,_ in traffic if m=="POST" or "/sources/" in p])
        self.assertEqual([t["task_id"] for t in self.api.request(BASE+"/threads/"+owner+"/task-links")["tasks"]],[tid])
        with self.observe() as explicit:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelectorAll('#linkedTaskList li[data-inline-batch]').length===2&&"
                          "document.querySelector('#linkedTaskList').innerText.includes('完整字段 1/1')","shown question did not execute")
        fresh,={t["task_id"] for t in self.api.request(BASE+"/threads/"+owner+"/task-links")["tasks"]}-{tid}
        result=self.call(port,"/api/tasks/"+fresh)[1]["result"]
        self.assertEqual(result["mode"],"literal-fields")
        for proof in (*values,"第 2 行","正文第 1 段","字段 A7 / 值 B7"):
            self.assertIn(proof,result["text"])
        self.assertEqual([(p,s) for m,p,s in explicit if m=="POST"],
                         [(BASE+"/threads/"+owner+"/attachment-batches",201)]+[("/api/tasks/"+fresh+"/files",200)]*3)
        self.b.navigate(f"http://127.0.0.1:{port}/#task={fresh}")
        self.b.expect("el('state').textContent==='已完成'&&el('mixedWithheldNextStep').hidden&&!el('result').hidden",
                      "refusal hint leaked onto a verified result")
        self.assertEqual(self.call(port,old)[1]["result"],withheld)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(defaultTest="MixedWithheld",verbosity=2)
