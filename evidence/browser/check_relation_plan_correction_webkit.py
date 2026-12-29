"""Which field blocks an unsent local relationship question? Real private GTK WebKit."""
import json
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main

from assistant_desktop import BASE
from evidence.browser.check_relation_plan_stale_webkit import RelationPlanStale, RAW, ENTITY_FIELD
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class RelationPlanCorrection(TestCase):
    setUp, setup_thread = RelationPlanStale.setUp, RelationPlanStale.setup_thread
    choose, poll, observe = RelationPlanStale.choose, RelationPlanStale.poll, RelationPlanStale.observe
    pick, edit, open = RelationPlanStale.pick, RelationPlanStale.edit, RelationPlanStale.open

    def test_changed_field_explains_block_without_reading_or_mutating_the_draft(self):
        a, sibling, model = self.setup_thread()
        b = self.b
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(win, 320, 568)
        b.expect("innerWidth===320&&innerHeight===568", "actual narrow WebKit viewport")
        b.act("for(const [proto,names] of [[Blob.prototype,['stream','slice']],[FileReader.prototype,['readAsDataURL','readAsBinaryString']]])"
              "for(const n of names){if(proto[n])proto[n]=function(){reads++;throw Error('premature read')}};"
              "window.selectedBefore=chatFileDraft().files.slice();window.intact=()=>reads===0&&"
              "chatFileDraft().files.length===selectedBefore.length&&chatFileDraft().files.every((f,i)=>f===selectedBefore[i]);"
              "window.changeInput=(e,s)=>{e.value=s;e.dispatchEvent(new Event('input',{bubbles:true}))};"
              "window.hintOf=e=>document.getElementById(e.getAttribute('aria-describedby')||'');"
              "window.fieldProblem=(e,word)=>{const h=hintOf(e);if(!h||h.hidden||!h.textContent.includes(word)||"
              "e.getAttribute('aria-invalid')!=='true')return false;const r=h.getBoundingClientRect(),i=e.getBoundingClientRect();"
              "return r.width>0&&r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight&&r.top>=i.bottom-1&&r.top-i.bottom<24};")
        with self.observe() as traffic:
            for cancel in (True, False):
                self.open()
                b.act("window.target=$('chatRelationPlanTargetField');target.focus();changeInput(target,"+json.dumps(ENTITY_FIELD)+")")
                b.expect("$('chatRelationPlanAdopt').disabled&&!$('chatRelationPlanQuestion').textContent&&"
                         "document.activeElement===target&&intact()", "duplicate column blocks and preserves originals")
                b.expect("fieldProblem(target,'实体列名')&&$('chatRelationPlanEntity').getAttribute('aria-invalid')!=='true'",
                         "duplicate target gives no adjacent, field-associated correction; only a generic footer")
                b.act("changeInput(target,'临时列 ');")
                b.expect("fieldProblem(target,'空格')&&$('chatRelationPlanAdopt').disabled", "trailing space not identified")
                b.act("target.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));changeInput(target,'［');")
                b.expect("target.getAttribute('aria-invalid')!=='true'&&hintOf(target)?.hidden&&$('chatRelationPlanAdopt').disabled",
                         "unfinished IME input treated as a confirmed error or eligible to adopt")
                b.act("target.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));")
                b.expect("fieldProblem(target,'字符')&&intact()", "invalid committed punctuation not identified")
                b.act("changeInput(target,'复核区域');")
                b.expect("hintOf(target).hidden&&target.getAttribute('aria-invalid')!=='true'&&"
                         "!$('chatRelationPlanAdopt').disabled&&$('chatRelationPlanQuestion').textContent.includes('复核区域')&&intact()",
                         "valid correction did not clear only the error and restore precise preview")
                if cancel:
                    keypress(b, 0xff1b)
                else:
                    b.act("$('chatRelationPlanAdopt').focus()")
                    keypress(b, 0xff0d)
                expected = RAW if cancel else "逐份核对这2份附件中「托盘代码」为「Islet-T5」的「复核区域」原文值"
                b.expect("$('prompt').value==="+json.dumps(expected)+"&&$('chatRelationPlanPane').hidden&&"
                         "document.activeElement===$('prompt')&&intact()", "cancel/adopt lost exact unsent draft or file order")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic), traffic)
            for t in (a,sibling):
                self.assertEqual(self.api.request(BASE+"/threads/"+t+"/task-links")["tasks"], [])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="RelationPlanCorrection", verbosity=2)
