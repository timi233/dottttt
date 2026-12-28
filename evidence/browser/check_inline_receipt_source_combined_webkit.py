"""One combined receipt/source focus witness on the exact staged ordinary Web UI.

Fresh synthetic offline originals; one actual completed task is reused at
390px and desktop. No model, real device, or external network.
"""

from ctypes import CDLL,c_int,c_void_p
import json
from threading import Event
from unittest import TestCase,TestSuite,TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler
from test_attachment_typed_field import txt,src,book_xml,cols,typed_row

QUESTION="逐份比较这8份附件中「架号」为「Tern-57」的「核对量」原文字面及原始类型"
DRAFT="未发出的另一个合成问题"
PANE="document.querySelector('#linkedTaskList [data-inline-receipt]')"
SUMMARY=PANE+".querySelector('summary')"
SLOTS=PANE+".querySelectorAll('[data-inline-received-slot]')"
BUTTONS="document.querySelectorAll('#linkedTaskList [data-inline-relation-compare-open]')"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
CLOSE="document.querySelector('#linkedTaskList .inline-xlsx-close')"


def materials():
    items=[txt(f"架号\t核对量\nTern-57\t核-{80+i}\n",name=f"合成盘点-{i}-"+"长文件名"*8+".txt")
           for i in range(1,8)]
    items.append(src("合成盘点-8-"+"长文件名"*8+".xlsx",
                     book_xml(cols(1,"架号","核对量")+typed_row(21,"Tern-57","n","88"))[1]))
    return tuple(items)


def visible(selector):
    return ("(()=>{const r="+selector+".getBoundingClientRect(),p=$('linkedTaskList').getBoundingClientRect();"
            "return r.width>0&&r.height>0&&r.top>=Math.max(0,p.top)-2&&r.bottom<=Math.min(innerHeight,p.bottom)+2})()")


class CombinedReceiptSourceVisibility(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    held=Harness.held
    pick=MixedFieldComposer.pick
    assert_single_batch=Harness.assert_single_batch

    def setup_card(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名合成盘点"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        items=materials();self.pick(items)
        self.b.act("$('prompt').value="+json.dumps(QUESTION)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&"+BUTTONS+".length===8&&"+PANE+"&&!"+PANE+".open",
                      "fresh exact completed comparison, receipt and eight source actions not available")
        task,=[row["task_id"] for row in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
        detail=self.api.request("/api/tasks/"+task)
        self.assertEqual(detail["state"],"complete")
        # Existing terminal status catch-up settles before monitoring the
        # combined explicit actions; no production timer is modified.
        self.poll();self.b.expect("linkedTaskRead===null","ordinary terminal detail not settled")
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').setSelectionRange(2,2)")
        self.pick((src("未发.txt",b"synthetic pending file"),))
        self.b.act("window.combinedDraftFile=chatFileDraft().files[0]")
        return a,b,task,items,detail,model

    def focus(self,selector,block="nearest"):
        self.b.act(selector+".scrollIntoView({block:"+json.dumps(block)+",inline:'nearest'});"+
                   selector+".focus({preventScroll:true})")
        self.b.expect("document.activeElement==="+selector+"&&"+visible(selector),
                      "explicit selected control itself not visible before keyboard activation")

    def receipt_unchanged(self,items):
        self.b.expect(PANE+"===window.combinedReceipt&&"+PANE+".open&&"+SLOTS+".length===8&&"+
                      "Array.from("+SLOTS+").map(x=>x.textContent).join('\\n')===window.combinedSlotText",
                      "source operation replaced, collapsed or altered the separate exact receipt")
        for i,(name,_,digest) in enumerate(items):
            slot=SLOTS+f"[{i}]"
            self.b.expect(slot+".dataset.inlineReceivedSlot==="+json.dumps(str(i+1))+"&&"+slot+
                          ".textContent.includes("+json.dumps(name)+")&&"+slot+".textContent.includes("+
                          json.dumps(digest)+")","receipt original slot or digest changed")

    def draft_unchanged(self):
        self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===2&&"+
                      "chatFileDraft().files[0]===window.combinedDraftFile&&$('chatFiles').children.length===1",
                      "combined source/receipt reading changed the unrelated unsent composer")

    def resize_desktop(self):
        gtk=CDLL("libgtk-3.so.0")
        win=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
        bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)(win,1160,800)
        self.b.expect("innerWidth>1050","actual desktop viewport not reached")

    def test_same_card_receipt_and_source_keyboard_and_delayed_focus_in_both_viewports(self):
        a,b,task,items,detail,model=self.setup_card()
        traffic=[];held=None;release=None;hold_path=None;real=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent",""):
                traffic.append((h.command,h.path,status))
                if h.command=="POST" and h.path==hold_path and status==200:
                    held.set()
                    if not release.wait(12):raise AssertionError("held actual source proof not released")
            return real(h,status,body,html)
        first="/api/tasks/"+task+"/sources/0/relation-compare"
        second="/api/tasks/"+task+"/sources/1/relation-compare"
        with patch.object(Handler,"reply",reply):
            try:
                for desktop in (False,True):
                    if desktop:self.resize_desktop()
                    else:self.b.expect("innerWidth===390","actual narrow viewport not reached")
                    before=len(traffic)
                    self.focus(SUMMARY);keypress(self.b,0xff0d)
                    self.b.expect(PANE+".open&&"+SLOTS+".length===8&&document.activeElement==="+SUMMARY,
                                  "explicit receipt open missing or stole focus")
                    self.b.act("window.combinedReceipt="+PANE+";window.combinedSlotText=Array.from("+SLOTS+").map(x=>x.textContent).join('\\n')")
                    self.receipt_unchanged(items)
                    self.assertEqual(traffic[before:],[],"explicit receipt expansion made a new request")
                    trigger=BUTTONS+"[0]"
                    self.focus(trigger,"center");keypress(self.b,0xff0d)
                    self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：核-81')&&"+
                                  "document.activeElement==="+VALUE+"&&"+visible(VALUE),
                                  "exact source not visible/focused with separate receipt expanded")
                    self.receipt_unchanged(items);self.draft_unchanged()
                    keypress(self.b,0xff1b)
                    self.b.expect(VALUE+".hidden&&document.activeElement==="+trigger+"&&"+visible(trigger),
                                  "Escape did not return to a visible exact source trigger")
                    self.receipt_unchanged(items)
                    self.assertEqual(traffic[before:],[("POST",first,200)])
                    # The user now deliberately switches to the open receipt
                    # summary while a different exact source response is held.
                    # Source DOM is above the summary: the late insert must
                    # not leave its focused summary outside the visible
                    # card/window intersection. Do not require unchanged
                    # scrollTop, since browser layout anchoring may adjust it.
                    held,release=Event(),Event();hold_path=second
                    trigger=BUTTONS+"[1]"
                    self.focus(trigger,"center");keypress(self.b,0xff0d);self.held(held)
                    self.focus(SUMMARY)
                    self.b.act("window.combinedFocusedSummary="+SUMMARY+";window.receiptGeometry=()=>{const s="+SUMMARY+
                               ".getBoundingClientRect(),p=$('linkedTaskList').getBoundingClientRect();return {width:innerWidth,summary:[s.top,s.bottom],list:[p.top,p.bottom],listScroll:$('linkedTaskList').scrollTop,pageScroll:scrollY,windowHeight:innerHeight}};"
                               "window.beforeLateReceiptGeometry=window.receiptGeometry()")
                    release.set();hold_path=None
                    self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：核-82')&&"+
                                  "document.activeElement===window.combinedFocusedSummary&&"+
                                  "window.combinedFocusedSummary==="+SUMMARY,
                                  "late source receipt stole focus from deliberately selected receipt summary")
                    try:
                        self.b.expect(visible(SUMMARY),
                                      "late source insertion pushed the still-focused receipt summary outside viewport")
                    except AssertionError:
                        # Geometry only; no private text or source bytes.
                        self.b.act("document.title=JSON.stringify({before:window.beforeLateReceiptGeometry,after:window.receiptGeometry()})")
                        self.b.spin(.12)
                        print("Actual synthetic focus geometry:",self.b._title(self.b.view).decode())
                        raise
                    self.b.expect("scrollY===window.beforeLateReceiptGeometry.pageScroll",
                                  "preserving same-card receipt focus scrolled the outer page")
                    self.receipt_unchanged(items);self.draft_unchanged()
                    # Explicitly close that source, then collapse the receipt,
                    # so resizing runs the same combined interaction without
                    # an extra task, reload, or automatic source read.
                    self.focus(CLOSE);keypress(self.b,0xff0d)
                    self.b.expect(VALUE+".hidden&&document.activeElement==="+trigger+"&&"+visible(trigger),
                                  "explicit source close failed to restore exact visible trigger")
                    self.receipt_unchanged(items)
                    self.focus(SUMMARY);keypress(self.b,0xff0d)
                    self.b.expect("!"+PANE+".open&&"+SLOTS+".length===0",
                                  "explicit receipt collapse retained prior detailed slots")
                    self.assertEqual(traffic[before:],[("POST",first,200),("POST",second,200)])
            finally:
                if release is not None:release.set()
        self.assert_single_batch(a,b,task,items)
        self.assertEqual(self.api.request("/api/tasks/"+task),detail)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([
        CombinedReceiptSourceVisibility("test_same_card_receipt_and_source_keyboard_and_delayed_focus_in_both_viewports")
    ])).wasSuccessful())
