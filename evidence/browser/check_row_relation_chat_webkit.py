"""Actual ordinary conversation relation query; fresh local synthetic originals.

The stock WebKit composer, service, SQLite, independently sealed source bytes
and Workbench handoff run in the existing private fixture. No model or egress.
"""
from base64 import b64encode
from contextlib import closing
from http.client import HTTPConnection
from time import monotonic
import json
import sqlite3
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_inline_source_draft_webkit import target_window
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, book_xml, cols, src
from test_proposal_http import request


HEADER=("箱架编号","保管区")
ENTITY="Harbor-54"
OTHER="Harbor-03"
VALUE="北库-17"
EXAMPLE="逐份核对这两份附件中「设备编号」为「ZX-01」的「保管库位」原文值"
QUESTION="逐份核对这两份附件中「箱架编号」为「Harbor-54」的「保管区」原文值"
BUTTON="$('chatRelationExample')"
CARD="document.querySelector('#linkedTaskList li[data-inline-batch]')"
REPORT="document.querySelector('#linkedTaskList .inline-task-result')"


def material(*, conflict=False,missing=False):
    rows=(txt("\t".join(HEADER)+"\n"+OTHER+"\t"+VALUE+"\n"+ENTITY+"\t"+VALUE+"\n",
              name="当前清点.txt"),
          book_xml(cols(1,*HEADER)+cols(7,OTHER,VALUE)+(
              "" if missing else cols(19,ENTITY,"南库-81" if conflict else VALUE))))
    return rows


class RowRelationChat(TestCase):
    setUp=Harness.setUp
    poll=Harness.poll
    choose=Harness.choose
    held=Harness.held
    observe=Harness.observe
    assert_single_batch=Harness.assert_single_batch
    pick=MixedFieldComposer.pick

    def setup(self, *, conflict=False,missing=False):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名清点"})["id"] for _ in range(2)]
        self.poll();self.choose(a);items=material(conflict=conflict,missing=missing);self.pick(items)
        self.b.expect("$('chatFiles').children.length===2","synthetic files not staged together")
        return a,b,items,model

    def test_edit_example_scope_and_stale_action_without_write(self):
        a,b,items,model=self.setup()
        with self.observe() as traffic:
            self.b.expect(BUTTON+"&&!"+BUTTON+".hidden&&!"+BUTTON+".disabled&&"+
             "$('chatFileStatus').textContent.includes('相同两列标题')",
             "eligible TXT/XLSX batch has no discoverable editable relation operation")
            self.b.act("window.savedRelationAction="+BUTTON+".onclick;"+BUTTON+".focus()")
            keypress(self.b,0xff0d)
            self.b.expect("$('prompt').value==="+json.dumps(EXAMPLE)+"&&"+
                          "$('prompt').value.slice($('prompt').selectionStart,$('prompt').selectionEnd)==='设备编号'&&"+
                          "document.activeElement===$('prompt')&&"+BUTTON+".hidden",
                          "explicit example did not leave user in an editable local draft")
            self.b.act("window.savedRelationAction();$('prompt').value="+json.dumps(QUESTION)+
                       ";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.choose(b)
            self.b.expect(BUTTON+".hidden&&!$('prompt').value&&!$('chatFiles').children.length",
                          "same-name sibling acquired relation example or originals")
            self.b.act("$('prompt').value='兄弟待发';window.savedRelationAction();"
                       "$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect("$('prompt').value==='兄弟待发'","stale action wrote to sibling")
            self.choose(a)
            self.b.expect("$('prompt').value==="+json.dumps(QUESTION)+"&&$('chatFiles').children.length===2&&"+BUTTON+".hidden",
                          "original staged query was not retained")
            self.b.act("$('prompt').value='';$('prompt').dispatchEvent(new Event('input',{bubbles:true}));"+
                       "window.savedRelationAction="+BUTTON+".onclick;")
            self.pick((src('旁项.json',b'{}'),))
            self.b.act("window.savedRelationAction()")
            self.b.expect(BUTTON+".hidden&&$('chatFiles').children.length===3&&!$('prompt').value",
                          "unsupported changed file selection retained a stale action")
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()

    def submit(self,a,items,*,succeed=True):
        self.b.act("$('prompt').value="+json.dumps(QUESTION)+
                   ";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&"+REPORT if succeed else "!sending&&"+CARD+
                          "?.textContent.includes('未给出部分值')","ordinary submit did not settle with the expected relation disposition")
            links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links),1)
            task=links[0]["task_id"];path="/api/tasks/"+task
            self.assertEqual([(url,status) for method,url,status in traffic if method=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201), *[(path+"/files",200)]*len(items)])
        detail=self.api.request(path)
        self.assertEqual(detail["state"],"complete" if succeed else "failed")
        return task,path,detail

    def export(self,path):
        with closing(HTTPConnection("127.0.0.1",self.srv.server_port,timeout=6)) as conn:
            conn.request("GET",path+"/result.md")
            r=conn.getresponse()
            return r.status,r.getheader("Content-Type"),r.read()

    def test_actual_completed_relation_report_handoff_and_source_receipt_lifecycle(self):
        a,b,items,model=self.setup()
        task,path,detail=self.submit(a,items)
        result=detail["result"]
        self.assertEqual(set(result),{"mode","text","files"})
        self.assertEqual(result["mode"],"literal-fields")
        self.assertEqual(result["files"],[{"filename":n,"sha256":h} for n,_,h in items])
        for proof in ("已核对原文关系 · 2 份附件",ENTITY,VALUE,"TXT 第 3 行","表头 A1/B1 · 实体 A19 / 值 B19","未调用模型"):
            self.assertIn(proof,result["text"])
        self.assertNotIn(OTHER,result["text"])
        self.b.expect(REPORT+".textContent==="+json.dumps(result["text"])+
                      "&&document.querySelectorAll('#linkedTaskList [data-inline-relation-open]').length===2",
                      "saved relation has no exact original row actions")
        code,mime,raw=self.export(path)
        self.assertEqual(code,200); self.assertIn("markdown",mime)
        self.assertIn(VALUE.encode(),raw); self.assertNotIn(OTHER.encode(),raw)
        # A completed task and its new-tab Workbench handoff do not move this
        # conversation or send the unsent follow-up. No source POST on opening.
        draft="这条未发\n保留选择"
        link=CARD+".querySelector('a')"
        self.b.act("$('prompt').value="+json.dumps(draft)+";$('prompt').setSelectionRange(2,4);"+link+".focus()")
        with self.observe() as traffic,target_window(self.b) as children:
            keypress(self.b,0xff0d)
            end=monotonic()+3
            while not children and monotonic()<end:self.b.spin(.03)
            self.assertEqual(len(children),1)
            children[0].expect(f"location.hash==='#task={task}'&&selected==='{task}'&&!el('result').hidden&&"
                               "el('result').textContent.includes("+json.dumps(VALUE)+")",
                               "new Workbench view not exact completed relation")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.expect("location.pathname==='/assistant'&&active==="+json.dumps(a)+
                          "&&$('prompt').value==="+json.dumps(draft)+"&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===4",
                          "new-tab original handoff moved conversation or draft")
        REL="document.querySelectorAll('#linkedTaskList [data-inline-relation-open]')"
        TXT=REL+"[0]"; XLSX=REL+"[1]"
        VALUE_NODE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
        STATUS="document.querySelector('#linkedTaskList .inline-xlsx-status')"
        PANEL="document.querySelector('#linkedTaskList .inline-xlsx-preview')"
        seen=[]; hold=Event(); release=Event(); finished=Event(); fault="slow"
        original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,status))
                if h.path==path+"/sources/0/relation" and status==200 and fault=="slow":
                    hold.set()
                    if not release.wait(12):raise AssertionError("real TXT relation receipt not released")
                    try:return original(h,status,body,html)
                    finally:finished.set()
                if h.path==path+"/sources/1/relation" and status==200:
                    if fault=="wrong-row":
                        body={**body,"value_anchor":{**body["value_anchor"],"row":7},
                              "context_refs":[*body["context_refs"][:2],{**body["context_refs"][2],"row":7}]}
                    elif fault=="wrong-scope":
                        body={**body,"scope_sha256":"0"*64}
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.assertEqual(seen,[])
                self.b.act(TXT+".focus()");keypress(self.b,0xff0d);self.held(hold)
                self.b.act(XLSX+".focus()");keypress(self.b,0xff0d)
                self.b.expect("!"+VALUE_NODE+".hidden&&"+VALUE_NODE+".textContent.includes('A19 / 值 B19')&&"+
                              VALUE_NODE+".textContent.includes("+json.dumps(ENTITY)+")&&"+
                              VALUE_NODE+".textContent.includes("+json.dumps(VALUE)+")&&document.activeElement==="+VALUE_NODE,
                              "exact Excel relation context and value were not displayed")
                release.set();self.held(finished);self.b.spin(.15)
                self.b.expect(VALUE_NODE+".textContent.includes('A19 / 值 B19')&&document.activeElement==="+VALUE_NODE,
                              "late TXT receipt overrode the newer Excel selection")
                keypress(self.b,0xff1b)
                self.b.expect(PANEL+".hidden&&document.activeElement==="+XLSX+"&&$('prompt').value==="+json.dumps(draft),
                              "Escape did not return focus or preserve unsent text")
                for bad in ("wrong-row","wrong-scope"):
                    fault=bad;keypress(self.b,0xff0d)
                    self.b.expect(VALUE_NODE+".hidden&&"+VALUE_NODE+".textContent===''&&"+
                                  STATUS+".textContent.includes('无法核对')","unbound source relation receipt was displayed")
                fault="normal";keypress(self.b,0xff0d)
                self.b.expect("!"+VALUE_NODE+".hidden&&"+VALUE_NODE+".textContent.includes("+json.dumps(VALUE)+")",
                              "exact relation did not recover on explicit choice")
                keypress(self.b,0xff1b)
                self.assert_single_batch(a,b,task,items)
                self.choose(b); self.b.expect("!"+REPORT+"&&$('prompt').value===''",
                                             "same-title sibling received relation or draft")
                self.choose(a)
                self.b.expect(REPORT+".textContent==="+json.dumps(result["text"])+"&&$('prompt').value==="+json.dumps(draft),
                              "saved relation or exact original draft failed to return")
                # Change an independently sealed sibling, not the selected
                # Excel original. The stock refresh and raw export must refuse.
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db,db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"changed synthetic sibling",task,items[0][0]))
                self.b.act("$('prompt').focus();$('prompt').setSelectionRange(3,3);"+XLSX+".click()")
                self.b.expect(VALUE_NODE+".hidden&&"+STATUS+".textContent.includes('无法核对')",
                              "source was rendered after real sibling digest change")
                self.poll()
                self.b.expect("!"+REPORT+"&&!"+PANEL+"&&"+CARD+".textContent.includes('未完成')&&"+
                              "document.activeElement===$('prompt')&&$('prompt').value==="+json.dumps(draft)+
                              "&&$('prompt').selectionStart===3","whole report remained visible or refresh stole newer draft")
                self.assertEqual(self.export(path)[0],409)
            finally:release.set()
        self.assertEqual(seen,[(path+"/sources/0/relation",200),*[(path+"/sources/1/relation",200)]*4,
                              (path+"/sources/1/relation",409)])
        model.assert_not_called()

    def refused(self,*,missing=False):
        a,b,items,model=self.setup(conflict=not missing,missing=missing)
        task,path,detail=self.submit(a,items,succeed=False)
        self.assertIsNone(detail["result"])
        self.b.expect("!"+REPORT+"&&!document.querySelector('[data-inline-relation-open]')&&"+
                      CARD+".textContent.includes('未完成')&&"+CARD+".textContent.includes('未给出部分值')&&"+
                      "!"+CARD+".textContent.includes("+json.dumps(VALUE)+")",
                      "failed exact relation presented partial value or success")
        self.assertEqual(self.export(path)[0],409)
        self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])
        model.assert_not_called()

    def test_conflicting_target_values_are_not_success(self):
        self.refused()

    def test_wrong_entity_equal_value_is_not_success(self):
        self.refused(missing=True)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="RowRelationChat",verbosity=2)
