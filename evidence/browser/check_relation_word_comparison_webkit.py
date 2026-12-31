"""Ordinary Web comparison including fresh stock Word table originals.

These files are generated locally for the actual private WebKit/HTTP/SQLite
fixture. No model, previous benchmark deck, customer file, or external service.
"""
from contextlib import closing
from http.client import HTTPConnection
import json
import sqlite3
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, src, book_xml, cols, typed_row
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table

HEAD=("卷架号","余量")
ENTITY="Bay-728"
OTHER="Bay-301"
OTHER2="Bay-309"
WORD_VALUE="003"
NATURAL="请帮我查一下「卷架号」为「Bay-728」时，「余量」原文值是什么？"
COMPARE="逐份比较这4份附件中「卷架号」为「Bay-728」的「余量」原文字面及原始类型"
EQUAL="逐份核对这4份附件中「卷架号」为「Bay-728」的「余量」原文值"
REPORT="document.querySelector('#linkedTaskList .inline-task-result')"
CARD="document.querySelector('#linkedTaskList [data-inline-batch]')"
ACTIONS="document.querySelectorAll('#linkedTaskList [data-inline-relation-compare-open]')"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
STATUS="document.querySelector('#linkedTaskList .inline-xlsx-status')"
PANE="document.querySelector('#linkedTaskList .inline-xlsx-preview')"
COMPARE_EXAMPLE="$('chatRelationCompareExample')"
EQUAL_EXAMPLE="$('chatRelationExample')"


def materials(*,duplicate=False):
    assert DOCX_AVAILABLE,"requires existing pinned python-docx 1.2.0 writer"
    # The two Word basenames and their target literal are identical, but
    # the bytes and physical row witnesses are not interchangeable.
    first=stock_table((HEAD,(OTHER,WORD_VALUE)),(HEAD,(ENTITY,WORD_VALUE)))
    second=stock_table(
        (HEAD,(OTHER2,WORD_VALUE),(ENTITY,WORD_VALUE)),
        (HEAD,(ENTITY if duplicate else "Bay-911","004")))
    return (src("原始盘点.docx",first),src("原始盘点.docx",second),
            txt("卷架号\t余量\nBay-728\t003\n",name="当班数据.txt"),
            book_xml(cols(1,*HEAD)+typed_row(21,ENTITY,"n","3")))


class WordRelationCompareWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    held=Harness.held
    assert_single_batch=Harness.assert_single_batch
    pick=MixedFieldComposer.pick

    def setup(self,**options):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名复核"})["id"] for _ in range(2)]
        self.poll();self.choose(a);items=materials(**options);self.pick(items)
        self.b.expect("$('chatFiles').children.length===4","actual fresh Word table batch not staged")
        return a,b,items,model

    def send(self,a,items,query,*,succeed):
        self.b.act("$('prompt').value="+json.dumps(query)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&"+(REPORT if succeed else CARD+"?.textContent.includes('未给出部分值')"),
                          "explicit local Word batch did not settle with expected disposition")
            task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            detail=self.api.request(path)
            self.assertEqual((detail["state"],detail["instruction"]),("complete" if succeed else "failed",query))
            self.assertEqual([(url,status) for m,url,status in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201), *[(path+"/files",200)]*len(items)])
        return task,path,detail

    def export(self,path):
        with closing(HTTPConnection("127.0.0.1",self.srv.server_port,timeout=6)) as conn:
            conn.request("GET",path+"/result.md");res=conn.getresponse()
            return res.status,res.read()

    def test_explicit_word_comparison_and_exact_same_name_sources(self):
        a,b,items,model=self.setup()
        PLAN="$('chatRelationPlanPane')"
        EQ="$('chatRelationPlanEqualMode')"
        CMP="$('chatRelationPlanCompareMode')"
        Q="$('chatRelationPlanQuestion')"
        ADOPT="$('chatRelationPlanAdopt')"
        with self.observe() as traffic:
            self.b.expect(COMPARE_EXAMPLE+"&&!"+COMPARE_EXAMPLE+".hidden&&!"+COMPARE_EXAMPLE+".disabled&&"+EQUAL_EXAMPLE+".hidden",
                          "Word table originals lack separate comparison or gained equality")
            self.b.act("window.localReads=0;for(const name of ['arrayBuffer','text','stream','slice']){const original=Blob.prototype[name];if(original)Blob.prototype[name]=function(...args){window.localReads++;return original.apply(this,args)}};"+COMPARE_EXAMPLE+".focus()")
            keypress(self.b,0xff0d)
            self.b.expect("$('prompt').value.includes('逐份比较')&&$('prompt').value.includes('原文字面及原始类型')",
                          "comparison example did not fill explicit draft")
            self.b.act("$('prompt').value="+json.dumps(NATURAL)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('chatRelationPlanOpen').click()")
            self.b.expect("!"+PLAN+".hidden&&"+EQ+".disabled&&"+CMP+".getAttribute('aria-pressed')==='false'&&"+
                          Q+".textContent===''&&"+ADOPT+".disabled&&$('send').disabled&&$('prompt').value==="+json.dumps(NATURAL),
                          "Word batch silently selected comparison or equality")
            self.b.expect("document.documentElement.scrollWidth<=innerWidth&&Array.from(document.querySelectorAll('#chatRelationPlanPane textarea,#chatRelationPlanPane button')).every(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.left>=0&&r.right<=innerWidth})",
                          "actual 390px Word plan controls overflowed viewport")
            self.b.act(EQ+".onclick();"+ADOPT+".click()")
            self.b.expect(Q+".textContent===''&&"+ADOPT+".disabled&&$('prompt').value==="+json.dumps(NATURAL),
                          "disabled equality or plan without choice could adopt")
            self.b.act(CMP+".focus()");keypress(self.b,0xff0d)
            self.b.expect(Q+".textContent==="+json.dumps(COMPARE)+"&&!"+ADOPT+".disabled&&$('send').disabled",
                          "explicit compare did not produce exact local question")
            self.b.act("window.staleMode="+CMP+".onclick;$('chatRelationPlanCancel').click();$('chatRelationPlanOpen').click();window.staleMode()")
            self.b.expect(Q+".textContent===''&&"+ADOPT+".disabled&&"+CMP+".getAttribute('aria-pressed')==='false'",
                          "closed plan retained Word comparison choice")
            self.b.act(CMP+".click();"+ADOPT+".click()")
            self.b.expect(PLAN+".hidden&&$('prompt').value==="+json.dumps(COMPARE)+"&&!$('send').disabled&&window.localReads===0&&$('chatFiles').children.length===4",
                          "adoption read files, wrote or lost original draft")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
        task,path,detail=self.send(a,items,COMPARE,succeed=True)
        result=detail["result"]
        self.assertEqual(result["files"],[{"filename":n,"sha256":h} for n,_,h in items])
        self.assertNotEqual(items[0][2],items[1][2])
        for token in ("已逐份比较原文关系 · 4 份附件","字面值：不一致；原始类型：不一致。",
            '附件 1 · "原始盘点.docx" · 正文第 2 张表 · 表头第 1 行 · 实体第 2 行第 1 列 / 值第 2 行第 2 列："003"〔原文类型：文本〕',
            '附件 2 · "原始盘点.docx" · 正文第 1 张表 · 表头第 1 行 · 实体第 3 行第 1 列 / 值第 3 行第 2 列："003"〔原文类型：文本〕',
            '实体 A21 / 值 B21："3"〔原文类型：数值（未格式化）〕',"不判断实际情况、单位或哪个版本有效。未调用模型"):
            self.assertIn(token,result["text"])
        self.assertNotIn(OTHER,result["text"]);self.assertNotIn(OTHER2,result["text"])
        self.b.expect(REPORT+".textContent==="+json.dumps(result["text"])+"&&"+ACTIONS+".length===4&&"+
                      "!document.querySelector('[data-inline-relation-open]')","comparison lacks exact Word proof actions")
        code,md=self.export(path);self.assertEqual(code,200);self.assertIn("正文第 2 张表".encode(),md)
        draft="下一条未发送草稿"
        self.b.act("$('prompt').value="+json.dumps(draft)+";$('prompt').setSelectionRange(2,2)")
        seen=[];proofs=[];hold=Event();release=Event();returned=Event()
        fault="slow";original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,status))
                if status==200 and h.path in (path+"/sources/0/relation-compare",path+"/sources/1/relation-compare"):
                    proofs.append((h.path,body))
                    if h.path==path+"/sources/0/relation-compare" and fault=="slow":
                        hold.set()
                        if not release.wait(12):raise AssertionError("real first Word receipt not released")
                        try:return original(h,status,body,html)
                        finally:returned.set()
                    if h.path==path+"/sources/1/relation-compare" and fault=="same-name-other":
                        body=proofs[0][1]
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                self.b.act(ACTIONS+"[0].focus()");keypress(self.b,0xff0d);self.held(hold)
                self.b.act(ACTIONS+"[1].focus()");keypress(self.b,0xff0d)
                context="正文第 1 张表 · 表头第 1 行 · 实体第 3 行第 1 列 / 值第 3 行第 2 列"
                expected=context+"\n表头：卷架号 / 余量\n实体：Bay-728\n原文值：003〔文本〕"
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==="+json.dumps(expected)+"&&document.activeElement==="+VALUE,
                              "second same-name Word proof lost physical table/row or text type")
                release.set();self.held(returned);self.b.spin(.12)
                self.b.expect(VALUE+".textContent==="+json.dumps(expected)+"&&document.activeElement==="+VALUE,
                              "late first Word receipt replaced exact second")
                keypress(self.b,0xff1b)
                self.b.expect(PANE+".hidden&&document.activeElement==="+ACTIONS+"[1]&&$('prompt').value==="+json.dumps(draft),
                              "Escape lost source button or unsent draft")
                fault="same-name-other";keypress(self.b,0xff0d)
                self.b.expect(VALUE+".hidden&&"+VALUE+".textContent===''&&"+STATUS+".textContent.includes('无法核对')",
                              "same-name same-value different physical Word proof displayed")
                fault="normal";keypress(self.b,0xff0d)
                self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent==="+json.dumps(expected),
                              "correct exact relation did not recover")
                keypress(self.b,0xff1b)
                self.assert_single_batch(a,b,task,items)
                self.choose(b);self.b.expect("!"+REPORT+"&&!$('prompt').value","same-title sibling inherited Word result")
                self.choose(a);self.b.expect(REPORT+".textContent==="+json.dumps(result["text"])+"&&$('prompt').value==="+json.dumps(draft),
                                             "Word compare did not survive exact round trip")
                with closing(sqlite3.connect(self.srv.workbench.db_path)) as db,db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                               (b"changed synthetic sibling",task,items[3][0]))
                self.b.act("$('prompt').focus();$('prompt').setSelectionRange(2,2);"+ACTIONS+"[1].click()")
                self.b.expect(VALUE+".hidden&&"+STATUS+".textContent.includes('无法核对')","unchanged Word shown after damaged XLSX")
                self.poll()
                self.b.expect("!"+REPORT+"&&!"+PANE+"&&"+CARD+".textContent.includes('未完成')&&"+
                              "document.activeElement===$('prompt')&&$('prompt').value==="+json.dumps(draft)+
                              "&&$('prompt').selectionStart===2","stale Word comparison survived or stole draft")
                self.assertEqual(self.export(path)[0],409)
            finally:release.set()
        self.assertEqual(seen,[(path+"/sources/0/relation-compare",200),*[(path+"/sources/1/relation-compare",200)]*3,
                               (path+"/sources/1/relation-compare",409)])
        for (_,proof),idx,table,row in [(proofs[0],0,2,2),(proofs[1],1,1,3)]:
            self.assertEqual((proof["kind"],proof["sha256"],proof["attachment"],proof["cell_type"],proof["value"]),
                             ("row-witness-compare",items[idx][2],idx+1,"text","003"))
            self.assertEqual(proof["context_refs"],[{"format":"docx","region":table,"row":r,"column":c}
                                                   for r,c in ((1,1),(1,2),(row,1))])
            self.assertEqual(proof["value_anchor"],{"format":"docx","region":table,"row":row,"column":2})
        model.assert_not_called()

    def test_duplicate_entity_across_word_tables_refuses_entire_report(self):
        a,b,items,model=self.setup(duplicate=True)
        # Strict named Word admission rejects the duplicate before adding
        # the second original. Do not mistake an incomplete frozen batch for
        # a processed comparison or expect the server to store unsafe input.
        self.b.act("$('prompt').value="+json.dumps(COMPARE)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&chatFileDraft()?.attempt&&$('chatFileStatus').textContent.includes('未确认收齐')",
                          "invalid Word source did not leave an explicit incomplete batch")
            task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            self.assertEqual([(p,status) for m,p,status in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201),(path+"/files",200),(path+"/files",400)])
        detail=self.api.request(path)
        self.assertEqual((detail["state"],detail["ready"],detail["result"]),("collecting",1,None))
        self.b.expect("!"+REPORT+"&&"+ACTIONS+".length===0&&"+CARD+".textContent.includes('附件尚未收齐')&&"+
                      "!"+CARD+".textContent.includes('003')&&$('prompt').value==="+json.dumps(COMPARE),
                      "duplicate Word source exposed partial values or lost frozen question")
        self.assertEqual(self.export(path)[0],409);model.assert_not_called()

    def test_pure_word_does_not_advertise_heterogeneous_relation_compare(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a=self.api.request(BASE+"/threads",{"title":"纯Word"})["id"]
        self.poll();self.choose(a);self.pick(materials()[:2])
        self.b.expect("$('chatFiles').children.length===2&&"+COMPARE_EXAMPLE+".hidden&&"+EQUAL_EXAMPLE+".hidden",
                      "pure Word gained unsupported mixed relation operation")
        with self.observe() as traffic:
            self.b.act("$('prompt').value="+json.dumps(NATURAL)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect("$('chatRelationPlanOpen').hidden&&$('chatRelationPlanPane').hidden",
                          "pure Word gained unsupported relation plan")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()

    def test_word_and_txt_both_text_literal_agreement_still_explicit_compare(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名"})["id"] for _ in range(2)]
        self.poll();self.choose(a);full=materials();items=(full[0],full[2]);self.pick(items)
        task,path,detail=self.send(a,items,COMPARE.replace("4份","2份"),succeed=True)
        self.assertIn("字面值：一致；原始类型：一致。",detail["result"]["text"])
        self.b.expect(REPORT+".textContent.includes('字面值：一致；原始类型：一致。')&&"+ACTIONS+".length===2",
                      "Word+TXT comparison converted implicitly into equality")
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_previous_canonical_withheld_word_txt_result_never_gains_comparison_sources(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"旧版合成比较"})["id"] for _ in range(2)]
        self.poll();self.choose(a)
        query="逐份比较这2份附件中「字段」为「Shelf-842」的「值」原文字面及原始类型"
        secret="OLD-LITERAL-713"
        # Simulate the previous generic dispatcher, not forged result prose:
        # its existing field-only Word admission recognizes these exact
        # standard headers. No old user records or blind fixtures are read.
        items=(src("旧版表.docx",stock_table((("字段","值"),("Shelf-842",secret)))),
               txt("字段\t值\nShelf-842\t"+secret+"\n",name="旧版文本.txt"))
        self.pick(items)
        with patch("server.RowComparisonPlan.parse",return_value=None),patch("server._comparison_requested",return_value=False):
            task,path,detail=self.send(a,items,query,succeed=True)
            old=detail["result"]
            self.assertEqual(old["mode"],"attachment-withheld")
            self.assertNotIn(secret,old["text"])
            prior=self.export(path)
            self.assertEqual(prior[0],200)
        # New exact operation recognition must not derive a comparison from
        # a legacy value-free result even though the original data could now
        # be processed in a separately registered new batch.
        with self.observe() as traffic:
            self.poll()
            self.b.expect(REPORT+".textContent==="+json.dumps(old["text"])+"&&"+ACTIONS+".length===0&&"+
                         "!document.querySelector('[data-inline-relation-open]')&&"+REPORT+".textContent.indexOf("+json.dumps(secret)+")===-1",
                          "legacy withheld result became actual relation source/answer after upgrade")
            self.assertEqual(self.api.request(path)["result"],old)
            self.assertEqual(self.export(path),prior)
            self.assertNotIn(secret.encode(),prior[1])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        self.assert_single_batch(a,b,task,items);model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="WordRelationCompareWebKit",verbosity=2)
