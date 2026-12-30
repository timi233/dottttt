"""A field selected for replacement in a staged batch stays selected on return."""
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import txt, word


class StagedInstructionRange(TestCase):
    setUp = Harness.setUp
    poll = Harness.poll
    choose = Harness.choose
    observe = Harness.observe
    pick = MixedFieldComposer.pick

    def test_correct_field_after_visiting_same_title_batch(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        a, b = (self.api.request(BASE + "/threads", {"title": "同名核对"})["id"] for _ in range(2))
        self.poll()
        self.choose(a)
        with self.observe() as traffic:
            self.b.act("window.ed=$('prompt');window.byteReads=0;const orig=File.prototype.arrayBuffer;"
                       "File.prototype.arrayBuffer=function(){byteReads++;return orig.apply(this,arguments)}")
            self.pick((txt("字段：甲"), word("字段：乙")))
            self.b.act("window.originals=chatFileDraft().files.slice();$('chatMixedFieldExample').focus()")
            keypress(self.b, 0xff0d)
            self.b.expect("document.activeElement===ed&&ed.value.slice(ed.selectionStart,ed.selectionEnd)==='负责人'",
                          "example did not put the field into replacement mode")
            self.b.act("window.original=ed.value;ed.setSelectionRange(ed.selectionStart,ed.selectionEnd,'backward')")
            self.choose(b)
            self.b.expect("ed.value===''&&!$('chatFiles').children.length", "sibling inherited staged draft")
            self.pick((txt("字段：丙"),))
            self.b.act("ed.value='草稿𠮷\\nB';ed.dispatchEvent(new Event('input',{bubbles:true}));"
                       "ed.setSelectionRange(2,4,'forward');window.bFile=chatFileDraft().files[0]")
            self.choose(a)
            self.b.expect("document.activeElement===ed&&ed.value===original&&"
                          "chatFileDraft().files.every((file,i)=>file===originals[i])",
                          "source scope or editor not restored")
            self.b.act("window.restoredDirection=ed.selectionDirection")
            keypress(self.b, ord("x"))
            self.b.act("document.title=JSON.stringify(ed.value)")
            self.b.spin(.08)
            self.assertEqual(json.loads(self.b._title(self.b.view)), "这两份附件的「x」是什么？",
                             "typing must replace the offered field, not append after the question")
            self.b.expect("restoredDirection==='backward'", "backward replacement direction lost")
            self.choose(b)
            self.b.expect("chatFileDraft().files.length===1&&chatFileDraft().files[0]===bFile&&"
                          "ed.selectionDirection==='forward'&&ed.value.slice(ed.selectionStart,ed.selectionEnd)==='𠮷'",
                          "sibling has a distinct multiline draft and Unicode selection")
            self.choose(a)
            self.b.expect("ed.selectionStart===ed.selectionEnd&&ed.value.slice(ed.selectionStart).startsWith('」')"
                          "&&byteReads===0", "return after replacement resurrected stale selection or read files")
            self.assertFalse(any(method == "POST" for method, _, _ in traffic))
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="StagedInstructionRange", verbosity=2)
