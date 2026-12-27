"""Staged mixed originals, ordinary Web composer and saved source receipts."""
from base64 import b64encode
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from test_attachment_typed_field import txt, word, book, cols, src


class MixedFieldComposer(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose
    observe = Harness.observe
    assert_single_batch = Harness.assert_single_batch

    def pick(self, items):
        data = [[name,b64encode(raw).decode()] for name,raw,_ in items]
        self.b.act("(()=>{const dt=new DataTransfer();for(const [n,s] of "+json.dumps(data)+
                   "){dt.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n))}"
                   "filePickerThread=active;$('chatFilePicker').files=dt.files;"
                   "$('chatFilePicker').dispatchEvent(new Event('change'));})()")

    def test_editable_example_scoped_to_exact_files_and_thread_then_one_real_task(self):
        model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b = [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        samples = (txt("仓区：南库\n交接编号：北-31"),word("工位：水台","交接编号：北-31"),book(cols(6,"交接编号","北-31")))
        self.poll()
        self.choose(a)
        self.pick(samples)
        self.b.expect("$('chatFiles').children.length===3","all three synthetic originals staged")
        self.b.expect("$('chatFileStatus').textContent.includes('同一文字字段')","supported mixed originals incorrectly advertised as unsupported")
        with self.observe() as traffic:
            self.b.expect("$('chatMixedFieldExample')&&!$('chatMixedFieldExample').hidden","action for supported exact mixed formats missing")
            self.b.act("$('chatMixedFieldExample').focus()")
            keypress(self.b,0xff0d)
            self.b.expect("document.activeElement===$('prompt')&&$('prompt').value==='这三份附件的「负责人」是什么？'&&"
                          "$('prompt').value.slice($('prompt').selectionStart,$('prompt').selectionEnd)==='负责人'",
                          "example did not select just the editable field in the original draft")
            self.b.act("$('prompt').setRangeText('交接编号');$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('newDraft').click()")
            self.b.expect("active===null&&!$('prompt').value&&!$('chatFiles').children.length&&$('chatMixedFieldExample').hidden",
                          "fresh draft inherited originals or template")
            self.choose(b)
            self.b.expect("!$('prompt').value&&!$('chatFiles').children.length&&$('chatMixedFieldExample').hidden","sibling inherited staged files")
            self.b.act("$('prompt').value='兄弟草稿';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.choose(a)
            self.b.expect("$('prompt').value==='这三份附件的「交接编号」是什么？'&&$('chatFiles').children.length===3&&$('chatMixedFieldExample').hidden",
                          "exact source draft and three staged files did not survive a round trip")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')","explicit send did not return a saved result")
            links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links),1)
            task=links[0]["task_id"]
            path="/api/tasks/"+task
            result=self.api.request(path)["result"]
            self.assertEqual(result["mode"],"literal-fields")
            for proof in ('3 份原件均记录为 "北-31"','第 2 行','正文第 2 段','字段 A6 / 值 B6','未调用模型'):
                self.assertIn(proof,result["text"])
            self.b.expect("document.querySelector('#linkedTaskList .inline-task-result').textContent==="+json.dumps(result["text"]),
                          "visible result differs from stored original evidence")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201)]+[(path+"/files",200)]*3)
            self.assert_single_batch(a,b,task,samples)
            self.choose(b)
            self.b.expect("$('prompt').value==='兄弟草稿'","original task affected sibling raw text")
        model.assert_not_called()

    def test_whitespace_unsupported_mix_and_stale_action_never_replace_or_send(self):
        a=self.api.request(BASE+"/threads",{"title":"草稿"})["id"]
        self.poll()
        self.choose(a)
        with self.observe() as traffic:
            self.pick((txt("字段：值"),word("字段：值")))
            self.b.expect("$('chatMixedFieldExample')&&!$('chatMixedFieldExample').hidden","missing eligible template")
            self.b.act("window.oldAction=$('chatMixedFieldExample').onclick;$('prompt').value='  ';"
                       "$('prompt').dispatchEvent(new Event('input',{bubbles:true}));window.oldAction()")
            self.b.expect("$('prompt').value==='  '&&$('chatMixedFieldExample').hidden","template overwrote meaningful whitespace")
            self.b.act("$('prompt').value='';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.pick((src('补充.json',b'{}'),))
            self.b.act("window.oldAction()")
            self.b.expect("$('chatFiles').children.length===3&&!$('prompt').value&&$('chatMixedFieldExample').hidden&&"
                          "$('chatFileStatus').textContent.includes('暂不支持')","unsupported or changed selection offered/wrote a guessed prompt")
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="MixedFieldComposer",verbosity=2)
