"""Cross-mode source receipts must not paint a same-name sibling or new visit."""
import json
import os
import sys
from threading import Event
from time import monotonic
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, src, book_xml, cols

EF,ENTITY,TF,VALUE="货箱代码","Osprey-J4","留样位","Mica-62"
EQUAL=f"逐份核对这2份附件中「{EF}」为「{ENTITY}」的「{TF}」原文值"
COMPARE=f"逐份比较这2份附件中「{EF}」为「{ENTITY}」的「{TF}」原文字面及原始类型"
T=txt(f"{EF}\t{TF}\nSparrow-C7\t{VALUE}\n{ENTITY}\t{VALUE}",name="同名留档.txt")
X=src("同名留档.xlsx",book_xml(cols(1,EF,TF)+cols(12,ENTITY,VALUE)+cols(17,"Sparrow-C7",VALUE))[1])
ROWS=(T,X)
EQ="document.querySelectorAll('#linkedTaskList [data-inline-relation-open]')"
CMP="document.querySelectorAll('#linkedTaskList [data-inline-relation-compare-open]')"
PANEL="document.querySelector('#linkedTaskList .inline-xlsx-preview')"
TEXT="document.querySelector('#linkedTaskList .inline-xlsx-value')"
STATUS="document.querySelector('#linkedTaskList .inline-xlsx-status')"
RAW="此处仅保留的原始草稿\n包括空格  "

@skipUnless(sys.platform=="linux" and os.environ.get("DISPLAY") and os.environ.get("DOT_TEST_PARENT_NETNS"),
            "isolated actual Linux WebKitGTK/X11 required")
class CompareSourceScope(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    held=Harness.held
    pick=MixedFieldComposer.pick
    observe=Harness.observe

    def submit(self,thread,question,button,heading):
        self.choose(thread)
        self.pick(ROWS)
        self.b.act("$('prompt').value="+json.dumps(question)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        self.b.act("$('send').click()")
        self.b.expect("!sending&&"+button+".length===2&&document.querySelector('#linkedTaskList .inline-task-result')?.textContent.includes("+
                      json.dumps(heading)+")", "fresh exact row result in current synthetic conversation")
        task,=[t["task_id"] for t in self.api.request(BASE+"/threads/"+thread+"/task-links")["tasks"]]
        row=self.api.request("/api/tasks/"+task)
        self.assertEqual(row["state"],"complete")
        return task,row

    def test_same_names_and_original_bytes_cross_mode_receipts_and_late_previous_visit(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名留样会话"})["id"] for _ in range(2)]
        self.poll()
        equal,equal_row=self.submit(a,EQUAL,EQ,"已核对原文关系 · 2 份附件")
        compare,compare_row=self.submit(b,COMPARE,CMP,"已逐份比较原文关系 · 2 份附件")
        self.assertNotEqual(equal,compare)
        self.assertEqual(equal_row["result"]["files"],compare_row["result"]["files"])
        old_path="/api/tasks/"+equal+"/sources/1/relation"
        new_path="/api/tasks/"+compare+"/sources/1/relation-compare"
        histories=[self.api.request(BASE+"/threads/"+t)["messages"] for t in (a,b)]
        old_body=[]
        seen=[]
        held,release,finished=Event(),Event(),Event()
        mode="normal"
        original=Handler.reply
        def respond(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,status))
                if h.path==old_path and status==200:
                    old_body.append(body)
                if h.path==new_path and status==200:
                    if mode=="old":
                        body=old_body[0] # unchanged genuine old-mode/task receipt
                    elif mode=="kind":
                        body={**body,"kind":old_body[0]["kind"]} # only mode mismatch
                    elif mode=="scope":
                        body={**body,"scope_sha256":old_body[0]["scope_sha256"]} # same files, wrong mode scope
                    elif mode=="late":
                        held.set()
                        if not release.wait(10):raise AssertionError("isolated held source response not released")
                        try:return original(h,status,body,html)
                        finally:finished.set()
            return original(h,status,body,html)
        with patch.object(Handler,"reply",respond):
            try:
                self.choose(a)
                self.b.expect(EQ+".length===2&&"+CMP+".length===0","old equality has no comparison source action")
                self.b.act(EQ+"[1].focus()");keypress(self.b,0xff0d)
                self.b.expect("!"+TEXT+".hidden&&"+TEXT+".textContent.includes('A12 / 值 B12')","positive old equality proof")
                self.assertEqual(len(old_body),1)
                keypress(self.b,0xff1b)
                self.choose(b)
                self.b.expect(CMP+".length===2&&"+EQ+".length===0","comparison has no equality source action")
                self.b.act("$('prompt').value="+json.dumps(RAW)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').setSelectionRange(2,5)")
                for mode in ("old","kind","scope"):
                    self.b.act(CMP+"[1].focus()");keypress(self.b,0xff0d)
                    self.b.expect(TEXT+".hidden&&"+TEXT+".textContent===''&&"+STATUS+".textContent.includes('无法核对')&&$('prompt').value==="+json.dumps(RAW),
                                  "wrong mode/task/scope receipt must not be painted")
                mode="late"
                self.b.act("window.retiredPanel="+PANEL+";window.retiredValue="+TEXT+";"+CMP+"[1].focus()");keypress(self.b,0xff0d)
                self.held(held)
                self.choose(a)
                self.b.expect(EQ+".length===2&&"+CMP+".length===0","switch to same-title other task")
                self.choose(b)
                self.b.expect(CMP+".length===2&&"+PANEL+".hidden&&$('prompt').value==="+json.dumps(RAW),
                              "return must not resurrect prior read")
                release.set();self.held(finished);self.b.spin(.15)
                self.b.expect("!retiredPanel.isConnected&&retiredValue.textContent===''&&"+PANEL+".hidden&&"+TEXT+".hidden&&"+TEXT+".textContent===''",
                              "late comparison receipt painted new visit or retained detached plaintext")
                mode="normal"
                self.b.act(CMP+"[1].focus()");keypress(self.b,0xff0d)
                self.b.expect("!"+TEXT+".hidden&&"+TEXT+".getAttribute('aria-label').includes('原始类型')&&"+
                              TEXT+".textContent.includes("+json.dumps(VALUE)+")&&$('prompt').value==="+json.dumps(RAW),
                              "fresh comparison gesture alone can read its exact source")
            finally:release.set()
        self.assertEqual(seen,[(old_path,200)]+[(new_path,200)]*5)
        self.assertEqual([self.api.request(BASE+"/threads/"+t)["messages"] for t in (a,b)],histories)
        self.assertEqual(self.api.request("/api/tasks/"+equal),equal_row)
        self.assertEqual(self.api.request("/api/tasks/"+compare),compare_row)
        model.assert_not_called()

if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="CompareSourceScope",verbosity=2)
