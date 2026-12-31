"""An unreadable original can be replaced at its exact unsent position.

The fixture supplies synthetic picker selections and one local browser read
failure; the ordinary Web UI, registration, uploads and SQLite are real.
"""
from base64 import b64encode
from ctypes import CDLL, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness, FIELD_TEXT
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src


class UnreadableOriginal(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    pick = MixedFieldComposer.pick
    observe = Harness.observe
    assert_single_batch = Harness.assert_single_batch

    def check_other_edits(self, width):
        # Unavailable middle original should keep its exact repair slot while
        # the user removes/appends a different, identically named document.
        window = CDLL("libgtk-3.so.0")
        top = bind(window,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
        bind(window,"gtk_window_resize",None,c_void_p,c_int,c_int)(top,width,680)
        self.b.expect(f"innerWidth==={width}","requested browser width")
        a,b = [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        items=[src("日报.txt",("负责人：苔青\n备注："+v).encode()) for v in ("甲","乙","丙","丁","戊")]
        self.pick(items[:3])
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        with self.observe() as traffic:
            self.b.act("window.frozen=chatFileDraft().files.slice();window.reads=[];const read=File.prototype.arrayBuffer;"
                       "File.prototype.arrayBuffer=function(){reads.push(this);if(this===frozen[1])"
                       "return Promise.reject(new DOMException('fixture','NotReadableError'));return read.call(this)};"
                       "$('prompt').value="+json.dumps(FIELD_TEXT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));"
                       "$('send').click()")
            self.b.expect("!sending&&reads.length===2&&!$('chatFileRepair').hidden","first failure did not settle")
            self.b.act("window.repairSlot=n=>!$('chatFileRepair').hidden&&$('chatFileRepair').innerText.includes('第 '+n+' 份');"
                       "window.oldPicker=$('chatFileRepair').querySelector('input');"
                       "$('chatFiles').children[0].querySelector('button').click()")
            self.b.expect("repairSlot(1)&&chatFileDraft().files[0]===frozen[1]&&reads.length===2",
                          "removing an earlier, different original lost the only repair action for the failed file")
            self.pick([items[3]])
            self.b.expect("repairSlot(1)&&chatFileDraft().files[0]===frozen[1]&&chatFileDraft().files[1]===frozen[2]"
                          "&&reads.length===2","adding a separate file hid or redirected the outstanding repair")
            self.choose(b)
            self.b.expect("$('chatFileRepair').hidden&&$('prompt').value===''", "sibling inherited failed slot or draft")
            self.choose(a)
            self.b.expect("repairSlot(1)&&$('prompt').value==="+json.dumps(FIELD_TEXT),
                          "return did not preserve the same failed slot and instruction")
            self.b.act("window.replaceAt=p=>{const dt=new DataTransfer();dt.items.add(new File([Uint8Array.from(atob("
                       +json.dumps(b64encode(items[4][1]).decode())+"),c=>c.charCodeAt(0))],'日报.txt'));"
                       "p.files=dt.files;p.dispatchEvent(new Event('change',{bubbles:true}))};replaceAt(oldPicker)")
            self.b.expect("repairSlot(1)&&chatFileDraft().files[0]===frozen[1]","retired picker modified this draft")
            self.b.act("replaceAt($('chatFileRepair').querySelector('input'))")
            self.b.expect("$('chatFileRepair').hidden&&reads.length===2&&chatFileDraft().files[1]===frozen[2]",
                          "local replacement read bytes or replaced other slot")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.act("$('send').click()")
            self.b.expect("!sending&&reads.length===5&&!!document.querySelector('#linkedTaskList .inline-task-result')",
                          "single explicit send did not complete")
            task,=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            task=task["task_id"]
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[(BASE+"/threads/"+a+"/attachment-batches",201)]
                             +[("/api/tasks/"+task+"/files",200)]*3)
            self.assert_single_batch(a,b,task,[items[4],items[2],items[3]])
        model.assert_not_called()

    def test_earlier_removal_and_append_narrow(self):
        self.check_other_edits(320)

    def test_earlier_removal_and_append_wide(self):
        self.check_other_edits(1160)

    def test_second_local_failure_and_exact_reselection_before_one_send(self):
        a,b = [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        items = [src("同名.txt", ("负责人：苔青\n版本："+v).encode()) for v in ("甲","乙","丙")]
        replacement=src("同名.txt","负责人：苔青\n版本：丁".encode())
        model=self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        with self.observe() as traffic:
            self.pick(items)
            self.b.act("window.group=chatFileDraft().files.slice();window.reads=[];const read=File.prototype.arrayBuffer;"
                       "File.prototype.arrayBuffer=function(){reads.push(this);if(this===group[1])"
                       "return Promise.reject(new DOMException('synthetic unreadable','NotReadableError'));return read.call(this)};"
                       "$('prompt').value="+json.dumps(FIELD_TEXT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
            self.b.expect("!sending&&reads.length===2","local read failure must settle before registration")
            self.assertEqual([m for m,_,_ in traffic if m=="POST"],[])
            self.b.expect("$('chatFileStatus').textContent.includes('第 2 份')","unreadable file is not identified by exact slot")
            self.b.expect("!!document.querySelector('#chatFileRepair input[type=file]')&&!$('chatFileRepair').hidden"
                          "&&$('chatFileRepair').innerText.includes('第 2 份')&&$('chatFileStatus').textContent.includes('同名.txt')",
                          "must distinguish failed middle original and offer replacement in place")
            self.b.act("window.savedPicker=$('chatFileRepair').querySelector('input[type=file]');"
                       "window.chooseReplacement=(picker,name,s)=>{const dt=new DataTransfer();if(name)dt.items.add(new File("
                       "[Uint8Array.from(atob(s),c=>c.charCodeAt(0))],name));picker.files=dt.files;"
                       "picker.dispatchEvent(new Event('change',{bubbles:true}))};"
                       "chooseReplacement(savedPicker,null,'');chooseReplacement(savedPicker,'不支持.pdf','YQ==')")
            self.b.expect("chatFileDraft().files.every((f,i)=>f===group[i])&&reads.length===2"
                          "&&!$('chatFileRepair').hidden&&$('chatFileStatus').textContent.includes('未替换')",
                          "cancel and invalid reselect must preserve all originals without reading")
            self.choose(b); self.choose(a)
            encoded=json.dumps(b64encode(replacement[1]).decode())
            self.b.act("chooseReplacement(savedPicker,'同名.txt',"+encoded+")")
            self.b.expect("chatFileDraft().files.every((f,i)=>f===group[i])&&reads.length===2",
                          "retired chooser must have no effect even after returning to the same conversation")
            self.b.act("chooseReplacement($('chatFileRepair').querySelector('input[type=file]'),'同名.txt',"+encoded+")")
            self.b.expect("chatFileDraft().files.length===3&&chatFileDraft().files[0]===group[0]"
                          "&&chatFileDraft().files[1]!==group[1]&&chatFileDraft().files[2]===group[2]"
                          "&&$('chatFileRepair').hidden&&document.activeElement===$('chatFileStatus')"
                          "&&reads.length===2&&$('prompt').value==="+json.dumps(FIELD_TEXT),
                          "exact middle position, first/last originals, and prompt must survive local replacement")
            self.assertEqual([m for m,_,_ in traffic if m=="POST"],[])
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!!document.querySelector('#linkedTaskList .inline-task-result')","explicit send produced no task")
            task,=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            task=task["task_id"]
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[(BASE+"/threads/"+a+"/attachment-batches",201)]
                             +[("/api/tasks/"+task+"/files",200)]*3)
            self.assert_single_batch(a,b,task,[items[0],replacement,items[2]])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__,defaultTest="UnreadableOriginal",verbosity=2)
