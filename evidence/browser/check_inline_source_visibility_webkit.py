"""Actual ordinary Web first-use and exact citation keyboard visibility.

Fresh synthetic loopback-only originals, no model or real device. Tests use
390px WebKitGTK and a separately resized ordinary desktop grid.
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

Q="逐份比较这8份附件中「柜号」为「Kite-88」的「数量」原文字面及原始类型"
DRAFT="准备下一条合成问题"
BUTTONS="document.querySelectorAll('#linkedTaskList [data-inline-relation-compare-open]')"
FIRST=BUTTONS+"[0]"
SECOND=BUTTONS+"[1]"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
STATUS="document.querySelector('#linkedTaskList .inline-xlsx-status')"


def materials():
    # Long display basenames exercise real wrapping while exact source bytes
    # and each identity remain distinct.
    items=[txt(f"柜号\t数量\nKite-88\t原件-{i}\n",name=f"合成仓库盘点记录-{i}-" + "长文件名" * 8 + ".txt") for i in range(1,8)]
    workbook=book_xml(cols(1,"柜号","数量")+typed_row(17,"Kite-88","n","8"))
    items.append(src("合成仓库盘点记录-8-"+"长文件名"*8+".xlsx",workbook[1]))
    return tuple(items)


def visible(selector):
    return ("(()=>{const r="+selector+".getBoundingClientRect(),p=$('linkedTaskList').getBoundingClientRect();"
            "return r.width>0&&r.height>0&&r.top>=Math.max(0,p.top)-2&&r.bottom<=Math.min(innerHeight,p.bottom)+2})()")


def wholly_clipped(selector):
    return ("(()=>{const r="+selector+".getBoundingClientRect(),p=$('linkedTaskList').getBoundingClientRect();"
            "return r.bottom<=Math.max(0,p.top)||r.top>=Math.min(innerHeight,p.bottom)})()")


class InlineSourceVisibility(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    held=Harness.held
    pick=MixedFieldComposer.pick
    assert_single_batch=Harness.assert_single_batch

    def first_use(self,desktop=False):
        if desktop:
            gtk=CDLL("libgtk-3.so.0")
            win=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
            bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)(win,1160,800)
        self.b.expect("innerWidth>1050" if desktop else "innerWidth===390","actual relevant viewport not reached")
        # Public first-use empty state and primary keyboard skip, no creation
        # or model. Attachment admission remains denied until exact thread.
        self.b.expect("state.ready&&state.threads.length===0&&active===null&&"+
                      "!$('send').disabled&&$('chatAddFiles').disabled&&"+
                      "$('chatFileStatus').textContent.includes('先新建或选择会话')&&"+
                      "document.documentElement.scrollWidth<=innerWidth",
                      "first-use state, attachment guard or viewport wrong")
        with self.observe() as traffic:
            self.b.act("document.querySelector('a.skip').focus()")
            keypress(self.b,0xff0d)
            self.b.expect("document.activeElement===$('prompt')&&"+
                          "(()=>{const r=$('prompt').getBoundingClientRect();return r.top>=0&&r.top<innerHeight&&r.width>0})()",
                          "first-use primary message editor unreachable by actual skip keyboard")
            self.assertFalse([r for r in traffic if r[0]=="POST"])
        self.assertEqual(self.api.request(BASE)["threads"],[])

    def setup_sources(self,desktop=False):
        self.first_use(desktop)
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"合成同名复核"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        items=materials()
        with self.observe() as traffic:
            self.pick(items)
            self.b.expect("$('chatFiles').children.length===8&&"+
                          "document.documentElement.scrollWidth<=innerWidth&&"+
                          "Array.from($('chatFiles').querySelectorAll('button')).every(b=>{const r=b.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth})",
                          "actual long attachment names or staged controls overflowed")
            self.b.act("$('prompt').value="+json.dumps(Q)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));")
            self.assertFalse([r for r in traffic if r[0]=="POST"],"staging unexpectedly submitted files")
            self.b.act("$('send').click()")
            self.b.expect("!sending&&"+BUTTONS+".length===8&&"+
                          "document.querySelector('#linkedTaskList .inline-task-result').textContent.includes('已逐份比较原文关系 · 8 份附件')",
                          "exact eight-file synthetic comparison and citation actions absent")
        task,=[row["task_id"] for row in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
        detail=self.api.request("/api/tasks/"+task)
        self.assertEqual(detail["state"],"complete")
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').setSelectionRange(3,3)")
        return a,b,task,items,detail,model

    def focus_source(self,selector):
        self.b.act(selector+".scrollIntoView({block:'center'});"+selector+".focus({preventScroll:true})")
        self.b.expect("document.activeElement==="+selector+"&&"+visible(selector),
                      "source trigger itself not visible/focused before keyboard activation")

    def selected_value(self,number):
        self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：原件-"+str(number)+"')&&"+
                      "document.activeElement==="+VALUE,"exact source receipt did not focus its actual value")
        try:
            self.b.expect(visible(VALUE),"focused exact source value clipped in real task viewport")
        except AssertionError:
            self.b.expect(wholly_clipped(VALUE),"focus geometry failure did not demonstrate invisible source value")
            self.fail("Exact source receipt focused a wholly invisible value below/above the task list")

    def restore_source(self,selector):
        keypress(self.b,0xff1b)
        self.b.expect(VALUE+".hidden&&"+VALUE+".textContent===''&&document.activeElement==="+selector,
                      "closing source did not return to its exact trigger")
        try:
            self.b.expect(visible(selector),"restored source trigger clipped in real viewport")
        except AssertionError:
            self.b.expect(wholly_clipped(selector),"restore failure did not demonstrate invisible source trigger")
            self.fail("Escape returned keyboard focus to a wholly invisible trigger")

    def run_case(self,desktop=False):
        a,b,task,items,detail,model=self.setup_sources(desktop)
        path="/api/tasks/"+task+"/sources/0/relation-compare"
        with self.observe() as traffic:
            self.focus_source(FIRST)
            keypress(self.b,0xff0d)
            self.selected_value(1)
            self.restore_source(FIRST)
            self.assertEqual([r for r in traffic if r[0]=="POST"],[("POST",path,200)])
            self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===3",
                          "source focus and close changed unrelated composer")
        self.assert_single_batch(a,b,task,items)
        self.assertEqual(self.api.request("/api/tasks/"+task),detail)
        model.assert_not_called()

    def test_mobile_exact_source_focus_and_escape_visible_in_long_task(self):
        self.run_case(False)

    def test_desktop_exact_source_focus_and_escape_visible_in_long_task(self):
        self.run_case(True)

    def test_delayed_source_does_not_scroll_or_steal_deliberately_moved_focus(self):
        a,b,task,items,detail,model=self.setup_sources(False)
        path="/api/tasks/"+task+"/sources/1/relation-compare"
        held,release=Event(),Event();seen=[];real=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.command=="POST" and h.path==path:
                seen.append(status);held.set()
                if not release.wait(12):raise AssertionError("actual held source response not released")
            return real(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.focus_source(SECOND);keypress(self.b,0xff0d);self.held(held)
                self.b.act("$('prompt').scrollIntoView({block:'center'});$('prompt').focus({preventScroll:true});"+
                           "$('prompt').setSelectionRange(3,3);window.originalListTop=$('linkedTaskList').scrollTop;window.originalPageTop=scrollY")
                self.b.expect("document.activeElement===$('prompt')","deliberate different editor move failed")
                release.set()
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：原件-2')&&"+
                              "document.activeElement===$('prompt')&&$('prompt').value==="+json.dumps(DRAFT)+"&&"+
                              "$('prompt').selectionStart===3&&$('linkedTaskList').scrollTop===window.originalListTop&&"+
                              "scrollY===window.originalPageTop", "late result stole focus or scrolled away from explicit editor move")
            finally:release.set()
        self.assertEqual(seen,[200])
        self.assert_single_batch(a,b,task,items)
        self.assertEqual(self.api.request("/api/tasks/"+task),detail)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    cases=[name for name in InlineSourceVisibility.__dict__ if name.startswith("test_")]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(InlineSourceVisibility(n) for n in cases)).wasSuccessful())
