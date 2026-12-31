"""Fresh real WebKit local relation-plan preview, edit, adopt, and explicit send.

The pre-adoption stage does not read the selected File objects or write any
service records. Only the usual separate Send button enters the R94 route.
"""
from unittest import TestCase, main
from unittest.mock import patch
import json

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import txt, book_xml, cols

ORIGINAL="请帮我查一下这批附件中，「柜架」等于「Kite-93」时，「库位」的原文值是什么？"
EXACT="逐份核对这2份附件中「托盘码」为「Tern-07」的「保管区」原文值"
FIRST="逐份核对这2份附件中「柜架」为「Kite-93」的「库位」原文值"
VALUES=("托盘码","Tern-07","保管区")
VALUE="冷架-42"
OPEN="$('chatRelationPlanOpen')"
PANE="$('chatRelationPlanPane')"
ADOPT="$('chatRelationPlanAdopt')"
QUESTION="$('chatRelationPlanQuestion')"
FIELDS=("chatRelationPlanEntityField","chatRelationPlanEntity","chatRelationPlanTargetField")


def materials():
    return (txt("托盘码\t保管区\nTern-04\t冷架-42\nTern-07\t冷架-42\n",name="当班台账.txt"),
            book_xml(cols(1,"托盘码","保管区")+cols(8,"Tern-04",VALUE)+cols(24,"Tern-07",VALUE)))


class RelationPlanWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    assert_single_batch=Harness.assert_single_batch
    pick=MixedFieldComposer.pick

    def setup(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名清点"})["id"] for _ in range(2)]
        self.poll();self.choose(a);items=materials();self.pick(items)
        self.b.expect("$('chatFiles').children.length===2","fresh synthetic originals not staged")
        self.b.act("$('prompt').value="+json.dumps(ORIGINAL)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        return a,b,items,model

    def test_editable_preview_then_only_explicit_separate_send(self):
        a,b,items,model=self.setup()
        with self.observe() as traffic:
            self.b.expect(OPEN+"&&!"+OPEN+".hidden&&!"+OPEN+".disabled","natural relation draft lacks an explicit local proposal")
            self.b.act("window.localReads=0;for(const name of ['arrayBuffer','text','stream','slice']){const original=Blob.prototype[name];if(original)Blob.prototype[name]=function(...args){window.localReads++;return original.apply(this,args)}};"
                       "for(const name of ['readAsArrayBuffer','readAsText','readAsDataURL','readAsBinaryString']){const original=FileReader.prototype[name];if(original)FileReader.prototype[name]=function(...args){window.localReads++;return original.apply(this,args)}};"+OPEN+".focus()")
            keypress(self.b,0xff0d)
            self.b.expect("!"+PANE+".hidden&&$('chatRelationPlanOriginal').textContent==="+json.dumps(ORIGINAL)+
                          "&&"+QUESTION+".textContent==="+json.dumps(FIRST)+"&&"+
                          "$('chatRelationPlanFiles').textContent.includes('当班台账.txt')&&$('chatRelationPlanFiles').textContent.includes('清单.xlsx')&&"+
                          "$('prompt').value==="+json.dumps(ORIGINAL)+"&&$('send').disabled&&window.localReads===0",
                          "proposal did not show exact original, file selection, and transformation without a read/write")
            for field,value in zip(FIELDS,VALUES):
                self.b.act("$("+json.dumps(field)+").value="+json.dumps(value)+";$("+json.dumps(field)+").dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect("document.documentElement.scrollWidth<=innerWidth&&Array.from(document.querySelectorAll('#chatRelationPlanPane textarea,#chatRelationPlanPane button')).every(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.left>=0&&r.right<=innerWidth})",
                          "actual 390px plan controls overflowed the viewport")
            self.b.expect(QUESTION+".textContent==="+json.dumps(EXACT)+"&&!"+ADOPT+".disabled",
                          "all three user-editable labels did not update the precise query")
            self.b.act("$('chatRelationPlanTargetField').focus()");keypress(self.b,0xff0d)
            self.b.expect("!"+PANE+".hidden&&$('send').disabled&&window.localReads===0&&$('prompt').value==="+json.dumps(ORIGINAL),
                          "Enter inside plan sent or silently adopted")
            self.b.act(ADOPT+".focus()");keypress(self.b,0xff0d)
            self.b.expect(PANE+".hidden&&$('prompt').value==="+json.dumps(EXACT)+
                          "&&document.activeElement===$('prompt')&&!$('send').disabled&&$('chatFiles').children.length===2&&window.localReads===0",
                          "adopt did not only fill the matching draft")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes("+json.dumps(VALUE)+")",
                          "explicit separate send did not run actual offline relation task")
            task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            detail=self.api.request(path)
            self.assertEqual(detail["instruction"],EXACT)
            self.assertEqual(detail["state"],"complete")
            self.assertIn("实体 A24 / 值 B24",detail["result"]["text"])
            self.assertNotIn("Tern-04",detail["result"]["text"])
            self.assertEqual([(url,status) for m,url,status in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201),(path+"/files",200),(path+"/files",200)])
        self.assert_single_batch(a,b,task,items)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="RelationPlanWebKit",verbosity=2)
