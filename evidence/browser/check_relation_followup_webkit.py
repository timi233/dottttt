"""Explicit local sealed-batch continuation in an actual WebKit conversation."""
from hashlib import sha256
from threading import Event
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, book_xml, cols, src

OLD="逐份比较这2份附件中「位/号」为「Port-11」的「库.位」原文字面及原始类型"
NEW="逐份比较这2份附件中「位/号」为「Port.22」的「库.位」原文字面及原始类型"
DRAFT="另一条未发草稿"
OPEN="document.querySelector('[data-inline-relation-followup-open]')"
PANE="document.querySelector('.inline-relation-followup')"
ENTITY="document.querySelector('[data-followup-entity]')"
QUERY="document.querySelector('[data-followup-query]')"
SEND="document.querySelector('[data-followup-submit]')"
RESULT="document.querySelector('[data-followup-result]')"
STATUS="document.querySelector('[data-followup-status]')"
CLOSE="document.querySelector('[data-followup-close]')"
ORIGINAL="document.querySelector('#linkedTaskList .inline-task-result')"


def materials():
    return (txt("位/号\t库.位\nPort-11\t东-17\nPort.22\t甲-09\n",name="交接.txt"),
            book_xml(cols(1,"位/号","库.位")+cols(8,"Port-11","东-17")+cols(15,"Port.22","乙-08")))


class RelationFollowupWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    held=Harness.held
    pick=MixedFieldComposer.pick
    assert_single_batch=Harness.assert_single_batch

    def setup(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名清点"})["id"] for _ in range(2)]
        self.poll();self.choose(a);items=materials();self.pick(items)
        self.b.act("$('prompt').value="+json.dumps(OLD)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&"+ORIGINAL+"?.textContent.includes('东-17')","fresh original comparison did not settle")
        task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
        path="/api/tasks/"+task
        detail=self.api.request(path)
        self.assertEqual(detail["state"],"complete")
        self.b.act("$('prompt').value="+json.dumps(DRAFT)+";$('prompt').setSelectionRange(2,2)")
        self.pick((src("未发送.txt",b"synthetic draft"),))
        return a,b,items,task,path,detail,model

    def test_explicit_followup_same_sealed_batch_not_another_upload_or_replace(self):
        a,b,items,task,path,old,model=self.setup()
        route=BASE+"/threads/"+a+"/tasks/"+task+"/relation-followup"
        manifest=[[n,h] for n,_,h in items]
        scope=sha256(json.dumps(["row-witness-compare-v1",sha256(OLD.encode()).hexdigest(),manifest],
                                ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()
        with self.observe() as traffic:
            self.b.expect(OPEN+"&&!"+OPEN+".disabled","verified completed comparison lacks exact batch followup action")
            self.b.act("window.savedLocalFile=chatFileDraft().files[0];window.followupWire=[];const previousFetch=window.fetch;window.fetch=function(url,opts){if(String(url).endsWith('/relation-followup'))window.followupWire.push(JSON.parse(opts.body));return previousFetch.apply(this,arguments)};"+OPEN+".focus()")
            keypress(self.b,0xff0d)
            self.b.expect(PANE+"&&"+PANE+".textContent.includes("+json.dumps(OLD)+")&&"+PANE+".textContent.includes('交接.txt')&&"+
                          PANE+".textContent.includes('清单.xlsx')&&"+SEND+".disabled&&document.activeElement==="+ENTITY+
                          "&&$('prompt').value==="+json.dumps(DRAFT),"independent local panel did not show exact scope/current draft")
            self.b.act(ENTITY+".value='Port-11';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect(SEND+".disabled&&"+QUERY+".textContent===''","original same entity offered an unapproved followup")
            self.b.act(ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect(QUERY+".textContent==="+json.dumps(NEW)+"&&!"+SEND+".disabled&&"+
                          "$('prompt').value==="+json.dumps(DRAFT),"exact old headers and edited broader entity not retained")
            self.b.act(ENTITY+".focus()");keypress(self.b,0xff0d)
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.act(SEND+".focus()");keypress(self.b,0xff0d)
            self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('甲-09')&&"+RESULT+".textContent.includes('乙-08')&&"+
                          RESULT+".textContent.includes('实体 A15 / 值 B15')&&"+STATUS+".textContent.includes('未保存新任务')&&document.activeElement==="+RESULT,
                          "actual complete independent followup evidence missing")
            expected_body={"epoch":self.api.request(BASE)["memory_create_epoch"],"source_scope_sha256":scope,
                           "instruction":NEW,"files":[{"filename":n,"sha256":h} for n,_,h in items]}
            self.b.expect("JSON.stringify(window.followupWire)===JSON.stringify(["+json.dumps(expected_body)+"])",
                          "followup wire scope and exact manifest differed from original")
            self.b.expect(ORIGINAL+".textContent==="+json.dumps(old["result"]["text"])+"&&$('prompt').value==="+json.dumps(DRAFT)+
                          "&&chatFileDraft().files[0]===window.savedLocalFile&&$('chatFiles').children.length===1&&$('prompt').selectionStart===2&&"+
                          "document.querySelectorAll('[data-inline-relation-compare-open]').length===2",
                          "ephemeral result replaced original comparison, added source egress, or modified main draft")
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],[(route,200)])
            self.assertEqual(self.api.request(path)["result"],old["result"])
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"][0]["task_id"],task)
            self.b.act(CLOSE+".click()")
            self.b.expect("!"+PANE+"&&document.activeElement==="+OPEN,"close did not return to exact original action")
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_late_new_entity_malformed_receipt_and_cross_thread_retire(self):
        a,b,items,task,path,old,model=self.setup()
        route=BASE+"/threads/"+a+"/tasks/"+task+"/relation-followup"
        self.b.act(OPEN+".click();"+ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}))")
        seen=[];hold=Event();release=Event();returned=Event();fault="wrong-proof";original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.path==route and h.command=="POST":
                seen.append(status)
                if status==200 and fault=="wrong-proof":
                    body={**body,"sources":[body["sources"][0],{**body["sources"][1],"value_anchor":
                                               {**body["sources"][1]["value_anchor"],"row":8}}]}
                elif status==200 and fault=="slow":
                    hold.set()
                    if not release.wait(12):raise AssertionError("actual followup receipt not released")
                    try:return original(h,status,body,html)
                    finally:returned.set()
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.b.act(SEND+".focus()");keypress(self.b,0xff0d)
                self.b.expect(RESULT+".hidden&&"+RESULT+".textContent===''&&"+STATUS+".textContent.includes('没有显示原值')",
                              "one wrong physical source exposed partial result")
                fault="slow";self.b.act(SEND+".focus()");keypress(self.b,0xff0d);self.held(hold)
                self.b.act("window.oldEntity="+ENTITY+";window.oldFollowupSubmit="+SEND+".onclick;"+
                           ENTITY+".value='Port-77';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+
                           ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}))")
                self.choose(b);self.choose(a)
                release.set();self.held(returned);self.b.spin(.12)
                self.b.expect("!"+PANE+"&&"+ORIGINAL+".textContent==="+json.dumps(old["result"]["text"])+"&&$('prompt').value==="+json.dumps(DRAFT),
                              "late abandoned entity/other conversation receipt recreated a panel")
                self.b.act(OPEN+".click();window.oldEntity.value='Port.22';window.oldEntity.dispatchEvent(new Event('input',{bubbles:true}));window.oldFollowupSubmit()")
                self.b.expect(PANE+"&&"+ENTITY+".value===''&&"+SEND+".disabled&&"+RESULT+".hidden",
                              "detached prior editor or callback wrote into new panel")
                fault="normal";self.b.act(ENTITY+".value='Port-77';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
                self.b.expect(RESULT+".hidden&&"+STATUS+".textContent.includes('没有显示原值')",
                              "missing entity returned partial evidence")
                self.b.act(ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
                self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('甲-09')","fresh exact continuation failed")
                self.b.act("$('prompt').value='新稿';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
                self.b.expect("!"+PANE+"&&$('prompt').value==='新稿'&&"+ORIGINAL+".textContent==="+json.dumps(old["result"]["text"]),
                              "main draft change retained old ephemeral followup")
            finally:release.set()
        self.assertEqual(seen,[200,200,409,200])
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_two_completed_same_name_batches_require_exact_explicit_card(self):
        a,b,items,first,path,old,model=self.setup()
        # A different complete batch in the same conversation has identical
        # basenames and schema, but independent contents and source pins.
        self.b.act("$('chatFiles').querySelector('button').click()")
        second_items=(txt("位/号\t库.位\nPort-11\t西-88\nPort.22\t丙-21\n",name="交接.txt"),
                      book_xml(cols(1,"位/号","库.位")+cols(8,"Port-11","西-88")+cols(15,"Port.22","丁-22")))
        self.pick(second_items)
        self.b.act("$('prompt').value="+json.dumps(OLD)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&document.querySelectorAll('#linkedTaskList [data-inline-batch]').length===2&&"+
                      "Array.from(document.querySelectorAll('.inline-task-result')).some(x=>x.textContent.includes('西-88'))",
                      "second same-name completed batch missing")
        links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
        second,=[row["task_id"] for row in links if row["task_id"]!=first]
        before={task:self.api.request("/api/tasks/"+task)["result"] for task in (first,second)}
        route=lambda task:BASE+"/threads/"+a+"/tasks/"+task+"/relation-followup"
        # Quote the CSS attribute value, not the task title or a list index.
        button=lambda task:"document.querySelector("+json.dumps('[data-inline-batch="'+task+'"] [data-inline-relation-followup-open]')+")"
        saved=[];seen=[];bad=False;original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST" and h.path in (route(first),route(second)):
                seen.append((h.path,status))
                if h.path==route(first) and status==200:saved.append(body)
                if h.path==route(second) and status==200 and bad:body=saved[0]
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act(button(first)+".click();"+ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
            self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('甲-09')&&!"+RESULT+".textContent.includes('丙-21')",
                          "older exact selected batch used the most recent same-name files")
            bad=True;self.b.act(button(second)+".click()")
            self.b.expect("document.querySelectorAll('.inline-relation-followup').length===1&&"+
                          ENTITY+".value===''&&"+RESULT+".hidden","switching exact card carried previous batch result")
            self.b.act(ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
            self.b.expect(RESULT+".hidden&&"+STATUS+".textContent.includes('没有显示原值')",
                          "same-name earlier batch receipt accepted in second batch")
            bad=False;self.b.act(SEND+".click()")
            self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('丙-21')&&"+RESULT+".textContent.includes('丁-22')&&"+
                          "!"+RESULT+".textContent.includes('甲-09')","second explicit batch did not retain own original values")
        self.assertEqual(seen,[(route(first),200),(route(second),200),(route(second),200)])
        self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],links)
        self.assertEqual({task:self.api.request("/api/tasks/"+task)["result"] for task in (first,second)},before)
        model.assert_not_called()

    def test_explicit_followup_focus_visible_inside_actual_narrow_scroll_card(self):
        a,b,items,task,path,old,model=self.setup()
        self.b.act(OPEN+".scrollIntoView({block:'center'});"+OPEN+".focus({preventScroll:true})")
        keypress(self.b,0xff0d)
        self.b.expect("document.activeElement==="+ENTITY+"&&(()=>{const r="+ENTITY+".getBoundingClientRect(),list=$('linkedTaskList').getBoundingClientRect();return r.top>=Math.max(0,list.top)-1&&r.bottom<=Math.min(innerHeight,list.bottom)+1})()",
                      "explicitly focused followup editor was clipped outside the narrow visible attachment list")
        self.b.act(ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".scrollIntoView({block:'center'});"+SEND+".focus({preventScroll:true})")
        keypress(self.b,0xff0d)
        self.b.expect("!"+RESULT+".hidden&&document.activeElement==="+RESULT+"&&(()=>{const r="+RESULT+".getBoundingClientRect(),list=$('linkedTaskList').getBoundingClientRect();return r.top>=Math.max(0,list.top)-2&&r.top<Math.min(innerHeight,list.bottom)})()",
                      "explicit result focus remained outside visible attachment list")
        self.b.expect("$('prompt').value==="+json.dumps(DRAFT)+"&&$('prompt').selectionStart===2&&$('chatFiles').children.length===1",
                      "revealing the explicitly requested panel changed the original composer")
        # A deliberate focus move after a second explicit read must prevent
        # automatic scrolling/focus when its actual late result arrives.
        route=BASE+"/threads/"+a+"/tasks/"+task+"/relation-followup"
        held,release=Event(),Event();original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and h.path==route and h.command=="POST" and status==200:
                held.set()
                if not release.wait(12):raise AssertionError("late real followup receipt not released")
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.b.act(ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".focus()")
                keypress(self.b,0xff0d);self.held(held)
                self.b.act("$('prompt').scrollIntoView({block:'nearest'});$('prompt').focus({preventScroll:true});window.savedListScroll=$('linkedTaskList').scrollTop")
                release.set()
                self.b.expect("!"+RESULT+".hidden&&document.activeElement===$('prompt')&&$('linkedTaskList').scrollTop===window.savedListScroll&&$('prompt').value==="+json.dumps(DRAFT),
                              "late unchanged result stole deliberately moved focus or scroll")
            finally:release.set()
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="RelationFollowupWebKit",verbosity=2)
