"""Ordinary chat: explicitly build a local row question without knowing parser syntax."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import book, cols, txt, src
from test_word_table_offline_field import stock_table


class ManualRelationEntry(TestCase):
    setUp, observe, choose, poll = Harness.setUp, Harness.observe, Harness.choose, Harness.poll
    pick = MixedFieldComposer.pick

    def test_three_attachments_blank_plan_cancel_edit_adopt_and_park(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        a,b = [self.api.request(BASE+"/threads", {"title":"交接核对"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        self.pick((txt("签收单号\t归档架号\nLark-074\t03", name="当日抄件.txt"),
                   src("当日记录.docx",stock_table((("签收单号","归档架号"),("Lark-074","04")))),
                   book(cols(1,"签收单号","归档架号"),cols(2,"Lark-074","03"))))
        self.b.expect("$('chatFiles').children.length===3&&!$('prompt').value","blank three-original draft")
        self.b.act("window.reads=0;window.filesBefore=chatFileDraft().files.slice();"
                   "for(const [p,names] of [[Blob.prototype,['arrayBuffer','text','stream','slice']],"
                   "[FileReader.prototype,['readAsText','readAsArrayBuffer','readAsDataURL','readAsBinaryString']]])"
                   "for(const n of names){if(p[n]){const fn=p[n];p[n]=function(...args){reads++;return fn.apply(this,args)}}}")
        with self.observe() as traffic:
            for cancel in (True,False):
                self.b.expect("!$('chatRelationPlanOpen').hidden&&!$('chatRelationPlanOpen').disabled",
                              "no direct editable plan from a blank three-file draft: would have to know the quoted grammar first")
                self.b.act("$('chatRelationPlanOpen').focus()"); keypress(self.b,0xff0d)
                self.b.expect("!$('chatRelationPlanPane').hidden&&$('chatRelationPlanAdopt').disabled&&"
                              "$('chatRelationPlanEqualMode').disabled&&$('chatRelationPlanCompareMode').getAttribute('aria-pressed')==='false'&&"
                              "Array.from(document.querySelectorAll('#chatRelationPlanPane textarea')).every(e=>!e.value)&&"
                              "document.activeElement===$('chatRelationPlanEntityField')&&$('send').disabled&&!reads",
                              "blank plan guessed fields/mode, read files, or left the sender enabled")
                self.b.act("for(const [id,val] of [['EntityField','签收单号'],['Entity','Lark-074'],['TargetField','归档架号']]){"
                           "const e=$('chatRelationPlan'+id);e.value=val;e.dispatchEvent(new Event('input',{bubbles:true}))}")
                self.b.expect("$('chatRelationPlanAdopt').disabled&&!$('chatRelationPlanQuestion').textContent",
                              "Word comparison must be selected explicitly")
                self.b.act("$('chatRelationPlanCompareMode').focus()"); keypress(self.b,0xff0d)
                q="逐份比较这3份附件中「签收单号」为「Lark-074」的「归档架号」原文字面及原始类型"
                self.b.expect("$('chatRelationPlanQuestion').textContent==="+json.dumps(q)+"&&!$('chatRelationPlanAdopt').disabled","exact edited preview")
                self.b.act("$('chatRelationPlan"+("Cancel" if cancel else "Adopt")+"').focus()"); keypress(self.b,0xff0d)
                self.b.expect("$('chatRelationPlanPane').hidden&&document.activeElement===$('prompt')&&"
                              "$('prompt').value==="+json.dumps("" if cancel else q)+"&&!reads","adopt/cancel only to same unsent composer")
            self.choose(b)
            self.b.expect("!$('prompt').value&&!$('chatFiles').children.length&&$('chatRelationPlanPane').hidden","sibling saw draft")
            self.choose(a)
            self.b.expect("$('prompt').value==="+json.dumps(q)+"&&chatFileDraft().files.length===3&&"
                          "chatFileDraft().files.every((f,i)=>f===filesBefore[i])&&!reads","original unsent task lost its question or files")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic),traffic)
            for thread in (a,b):
                self.assertEqual(self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"],[])
        model.assert_not_called()

    def test_only_empty_matching_draft_can_start_a_blank_plan(self):
        a,b=[self.api.request(BASE+"/threads",{"title":"相同标题"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        self.pick((txt("批号\t批次\nA\tB"),book(cols(1,"批号","批次"))))
        with self.observe() as traffic:
            self.b.expect("!$('chatRelationPlanOpen').hidden","manual action on eligible blank draft")
            self.b.act("window.oldBlank=$('chatRelationPlanOpen').onclick")
            self.choose(b); self.b.act("oldBlank()")
            self.b.expect("$('chatRelationPlanPane').hidden&&$('chatRelationPlanOpen').hidden","stale callback opened sibling plan")
            self.choose(a)
            self.b.act("window.otherOpen=$('chatRelationPlanOpen').onclick;$('prompt').value='  ';"
                       "$('prompt').dispatchEvent(new Event('input',{bubbles:true}));otherOpen()")
            self.b.expect("$('chatRelationPlanOpen').hidden&&$('chatRelationPlanPane').hidden&&$('prompt').value==='  '",
                          "manual blank plan offered or overwrote a nonempty unsent draft")
            self.b.act("$('prompt').value='';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.pick((src("附注.json",b'{}'),))
            self.b.act("otherOpen();oldBlank()")
            self.b.expect("$('chatRelationPlanOpen').hidden&&$('chatRelationPlanPane').hidden&&"
                          "!$('prompt').value&&$('chatFiles').children.length===3","unsupported third original gained a plan")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic),traffic)


if __name__=="__main__":
    private_display()
    main(module=__name__, defaultTest="ManualRelationEntry", verbosity=2)
