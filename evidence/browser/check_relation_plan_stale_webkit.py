"""Independent actual ordinary relation plan stale-state/IME witness.

Private synthetic files and loopback only. No file reads before explicit send,
no inference or user device. Uses the normal composer/file picker.
"""
from base64 import b64encode
import json
import os
import sys
from threading import Event
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import book_xml, cols, src, txt

ENTITY_FIELD, ENTITY, TARGET_FIELD = "托盘代码", "Islet-T5", "登记舱"
RAW=f"帮我查一下这些附件里「{ENTITY_FIELD}」为「{ENTITY}」时「{TARGET_FIELD}」原文是什么？"
EXACT=f"逐份核对这2份附件中「{ENTITY_FIELD}」为「{ENTITY}」的「{TARGET_FIELD}」原文值"
T=txt(f"{ENTITY_FIELD}\t{TARGET_FIELD}\n{ENTITY}\tTern-803\nDelta-V2\tTern-803",name="合成.tsv.txt")
B=src("合成.xlsx",book_xml(cols(1,ENTITY_FIELD,TARGET_FIELD)+cols(11,ENTITY,"Tern-803")+cols(17,"Delta-V2","Tern-803"))[1])

@skipUnless(sys.platform=="linux" and os.environ.get("DISPLAY") and os.environ.get("DOT_TEST_PARENT_NETNS"),
            "private Linux WebKitGTK/X11 and isolated loopback required")
class RelationPlanStale(TestCase):
    setUp=Harness.setUp
    poll=Harness.poll
    choose=Harness.choose
    observe=Harness.observe
    held=Harness.held

    def setup_thread(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名合成会话"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        self.b.act("""window.reads=0;window.oldAB=Blob.prototype.arrayBuffer;window.oldText=Blob.prototype.text;
                window.oldFR=FileReader.prototype.readAsArrayBuffer;window.oldRT=FileReader.prototype.readAsText;
                Blob.prototype.arrayBuffer=function(){reads++;throw Error('premature arrayBuffer')};
                Blob.prototype.text=function(){reads++;throw Error('premature text')};
                FileReader.prototype.readAsArrayBuffer=function(){reads++;throw Error('premature file read')};
                FileReader.prototype.readAsText=function(){reads++;throw Error('premature file read')};""")
        self.pick((T,B))
        self.edit(RAW)
        self.b.expect("reads===0&&$('chatFiles').children.length===2","draft must contain exactly two staged original objects")
        return a,b,model

    def edit(self,raw):
        self.b.act("$('prompt').value="+json.dumps(raw)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")

    def pick(self,items):
        data=[[n,b64encode(raw).decode()] for n,raw,_ in items]
        self.b.act("""(()=>{const p=new DataTransfer();for(const [n,s] of """+json.dumps(data)+
                   """){p.items.add(new File([Uint8Array.from(atob(s),c=>c.charCodeAt(0))],n,{lastModified:1700000000000}))}
                   filePickerThread=active;$('chatFilePicker').files=p.files;
                   $('chatFilePicker').dispatchEvent(new Event('change'));})()""")

    def open(self):
        self.b.expect("$('chatRelationPlanOpen')&&!$('chatRelationPlanOpen').hidden&&!$('chatRelationPlanOpen').disabled",
                      "valid natural plan must offer review")
        self.b.act("$('chatRelationPlanOpen').focus()")
        keypress(self.b,0xff0d)
        self.b.expect("!$('chatRelationPlanPane').hidden&&!$('chatRelationPlanAdopt').disabled",
                      "explicit review open for valid three literals")
        self.b.act("window.oldAdoptControl=$('chatRelationPlanAdopt');window.oldAdopt=oldAdoptControl.onclick")

    def stale(self):
        # Test a retained callback from the retired exact plan, not a newly
        # opened current plan. Browsers can deliver queued old DOM actions.
        self.b.act("if(typeof oldAdopt==='function')oldAdopt.call(oldAdoptControl,new Event('click'));else oldAdoptControl.click()")

    def expect_raw(self):
        self.b.expect("$('prompt').value==="+json.dumps(RAW)+"&&reads===0",
                      "retired plan must not modify exact original draft or read files")

    def test_retired_plan_after_prompt_aba_thread_round_trip_ime_and_same_metadata_file_replacement(self):
        a,b,model=self.setup_thread()
        with self.observe() as traffic:
            self.open()
            self.edit(RAW+" ")
            self.edit(RAW)
            self.stale();self.expect_raw()
            self.open()
            self.choose(b);self.choose(a)
            self.stale();self.expect_raw()
            self.open()
            self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}))")
            self.stale();self.expect_raw()
            self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            self.stale();self.expect_raw()
            self.open()
            self.b.act("$('chatRelationPlanEntity').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}))")
            self.stale();self.expect_raw()
            self.b.expect("$('chatRelationPlanAdopt').disabled","active plan field IME must disable adoption")
            self.b.act("$('chatRelationPlanEntity').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            self.b.act("$('chatRelationPlanCancel').click()")
            self.expect_raw()
            self.open()
            # Preserve the file metadata and staged position, but replace
            # the actual original object via the existing remove+pick lane.
            self.b.act("window.oldFile=chatFileDraft().files[1];$('chatFiles').lastElementChild.querySelector('button').click()")
            self.b.act("""(()=>{const dt=new DataTransfer();
              dt.items.add(new File([new Uint8Array(oldFile.size)],oldFile.name,{lastModified:oldFile.lastModified}));
              filePickerThread=active;$('chatFilePicker').files=dt.files;
              $('chatFilePicker').dispatchEvent(new Event('change'));})()""")
            self.b.expect("chatFileDraft().files.length===2&&chatFileDraft().files[1]!==oldFile&&"
                          "chatFileDraft().files[1].name===oldFile.name&&chatFileDraft().files[1].size===oldFile.size&&"
                          "chatFileDraft().files[1].lastModified===oldFile.lastModified","fresh distinct same-metadata file")
            self.stale();self.expect_raw()
            for thread in (a,b):
                self.assertEqual(self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"],[])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()

    def test_late_prior_plan_field_ime_cannot_end_or_edit_new_plan_input(self):
        a,_,model=self.setup_thread()
        with self.observe() as traffic:
            self.open()
            self.b.act("window.retiredEntityNode=$('chatRelationPlanEntity');"
                       "retiredEntityNode.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));"
                       "$('chatRelationPlanCancel').click()")
            self.expect_raw()
            self.open()
            self.b.act("window.liveEntityNode=$('chatRelationPlanEntity');"
                       "liveEntityNode.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}))")
            self.b.expect("$('chatRelationPlanAdopt').disabled","new plan field is composing")
            self.b.act("retiredEntityNode.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            self.b.expect("$('chatRelationPlanAdopt').disabled&&$('chatRelationPlanQuestion').textContent===''",
                          "retired input's delayed IME event must not unlock a new input")
            self.stale();self.expect_raw()
            self.b.act("retiredEntityNode.value='Other-stale';"
                       "retiredEntityNode.dispatchEvent(new Event('input',{bubbles:true}));"
                       "liveEntityNode.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}))")
            self.b.expect("liveEntityNode!==retiredEntityNode&&!retiredEntityNode.isConnected&&"
                          "liveEntityNode.value==="+json.dumps(ENTITY)+"&&"
                          "$('chatRelationPlanQuestion').textContent==="+json.dumps(EXACT)+"&&"
                          "!$('chatRelationPlanAdopt').disabled",
                          "only the new field may settle its plan; old input must not replace it")
            self.b.act("$('chatRelationPlanCancel').click()")
            self.expect_raw()
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
        model.assert_not_called()

    def test_unquoted_qualifier_negative_and_multi_entity_are_not_suggestion_or_write(self):
        a,_,model=self.setup_thread()
        from attachment_row_witness import propose_row_relation
        variants=(RAW.replace("为「","不为「"),RAW.replace("为「","不是「"),
                  RAW.replace("时「","或「Delta-V2」时「"),
                  RAW.replace("这些附件里","最新这一份附件里"),
                  RAW.replace("这些附件里","这两份附件中仅第一份"),
                  RAW+"另请输出全部原文。",
                  RAW+"\n",RAW.replace("「登记舱」","「登记舱」「保管区」"),
                  RAW.replace("「Islet-T5」","“Islet-T5”"),
                  RAW.replace("「Islet-T5」","「Islet-T5 / Delta-V2」"))
        with self.observe() as traffic:
            self.open()
            for raw in variants:
                self.assertIsNone(propose_row_relation(raw,2))
                self.edit(raw)
                self.stale()
                self.b.expect("$('prompt').value==="+json.dumps(raw)+
                              "&&$('chatRelationPlanOpen').hidden&&$('chatRelationPlanPane').hidden&&reads===0",
                              "ambiguous or qualified user draft must not receive guessed plan or lose its exact raw text")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
        model.assert_not_called()

    def test_explicit_adoption_is_local_and_retired_plan_cannot_touch_a_frozen_batch(self):
        a,_,model=self.setup_thread()
        with self.observe() as traffic:
            self.open()
            self.b.act("$('chatRelationPlanAdopt').focus()")
            keypress(self.b,0xff0d)
            # Canonical reviewed query is editable but not automatically sent.
            self.b.expect("$('prompt').value==="+json.dumps(EXACT)+"&&reads===0&&!sending",
                          "adoption should only change composer")
            self.b.spin(.2)
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
        # Restore ordinary browser file APIs only for an explicit send.
        self.b.act("Blob.prototype.arrayBuffer=oldAB;Blob.prototype.text=oldText;"
                   "FileReader.prototype.readAsArrayBuffer=oldFR;FileReader.prototype.readAsText=oldRT")
        entered,release=Event(),Event()
        with self.observe() as traffic:
            # Chain observer rather than replace it; it still records each
            # actual response when the held registration becomes visible.
            current=Handler.reply
            def hold(handler,status,body,html=False):
                if handler.server is self.srv and handler.command=="POST" and handler.path==BASE+"/threads/"+a+"/attachment-batches":
                    entered.set()
                    if not release.wait(8):raise AssertionError("fixture release did not arrive")
                return current(handler,status,body,html)
            with patch.object(Handler,"reply",hold):
                try:
                    self.b.act("$('send').focus()")
                    keypress(self.b,0xff0d)
                    self.held(entered)
                    self.b.expect("sending&&chatFileDraft().attempt&&$('prompt').readOnly",
                                  "actual registration receipt held after exact draft freeze")
                    self.stale()
                    self.b.expect("$('prompt').value==="+json.dumps(EXACT)+"&&"
                                  "chatFileDraft().attempt.manifest.instruction==="+json.dumps(EXACT)+"&&sending",
                                  "retired plan must not modify frozen registered instruction")
                finally:release.set()
                self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes('Tern-803')",
                              "explicit once send completes original relation only")
            posts=[(m,p) for m,p,_ in traffic if m=="POST"]
            links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links),1)
            task=links[0]["task_id"]
            self.assertEqual(posts,[("POST",BASE+"/threads/"+a+"/attachment-batches")]+[("POST","/api/tasks/"+task+"/files")]*2)
            self.assertEqual(self.api.request("/api/tasks/"+task)["instruction"],EXACT)
        model.assert_not_called()

if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="RelationPlanStale",verbosity=2)
