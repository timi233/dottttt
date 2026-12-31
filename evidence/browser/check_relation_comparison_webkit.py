"""Real ordinary chat comparison of fresh sealed TXT/XLSX row originals.

All evidence is synthetic, private local WebKit/HTTP/SQLite. The compare
operation requires its own explicit choice and ordinary separate send.
"""
from http.client import HTTPConnection
from contextlib import closing
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import txt, src, book_xml, cols, typed_row

NATURAL="帮我查一下「箱号」是「Sail-42」的「余量」原文是什么？"
COLS=("箱号","余量")
ENTITY="Sail-42"
OTHER="Sail-11"
EQUAL="逐份核对这4份附件中「箱号」为「Sail-42」的「余量」原文值"
COMPARE="逐份比较这4份附件中「箱号」为「Sail-42」的「余量」原文字面及原始类型"
REPORT="document.querySelector('#linkedTaskList .inline-task-result')"
CARD="document.querySelector('#linkedTaskList [data-inline-batch]')"
OPEN="$('chatRelationPlanOpen')"
COMPARE_MODE="$('chatRelationPlanCompareMode')"
EQUAL_MODE="$('chatRelationPlanEqualMode')"
PREVIEW="$('chatRelationPlanQuestion')"
ADOPT="$('chatRelationPlanAdopt')"
PANE="$('chatRelationPlanPane')"
EXAMPLE="$('chatRelationCompareExample')"
ACTIONS="document.querySelectorAll('#linkedTaskList [data-inline-relation-compare-open]')"
VALUE="document.querySelector('#linkedTaskList .inline-xlsx-value')"
STATUS="document.querySelector('#linkedTaskList .inline-xlsx-status')"


def workbook(name,row,kind,value,*,target=ENTITY):
    item=book_xml(cols(1,*COLS)+cols(3,OTHER,"7")+typed_row(row,target,kind,value)) if target!=OTHER else book_xml(cols(1,*COLS)+typed_row(row,target,kind,value))
    return src(name,item[1])


def materials(*,short=False,missing=False,text_diff=False,text_same=False):
    plain=txt("箱号\t余量\nSail-11\t1\nSail-42\t1\n",name="盘点甲.txt")
    if text_diff or text_same:
        sheet=book_xml(cols(1,*COLS)+cols(3,OTHER,"7")+cols(17,ENTITY,"9" if text_diff else "1"))
        return plain,src("同为文本.xlsx",sheet[1])
    numeric=workbook("台账乙.xlsx",17,"n","1",target=OTHER if missing else ENTITY)
    return (plain,numeric) if short else (plain,numeric,
        workbook("确认丙.xlsx",19,"b","1"),workbook("日期丁.xlsx",24,"d","2026-04-06"))


class RelationCompareWebKit(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    assert_single_batch=Harness.assert_single_batch
    pick=MixedFieldComposer.pick

    def setup(self,**options):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("offline only")))
        a,b=[self.api.request(BASE+"/threads",{"title":"同名复核"})["id"] for _ in range(2)]
        self.poll();self.choose(a);items=materials(**options);self.pick(items)
        self.b.expect(f"$('chatFiles').children.length==={len(items)}","fresh batch not staged")
        return a,b,items,model

    def send(self,a,items,query,*,succeed):
        self.b.act("$('prompt').value="+json.dumps(query)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            self.b.act("$('send').click()")
            self.b.expect("!sending&&"+(REPORT if succeed else CARD+"?.textContent.includes('未给出部分值')"),
                          "explicit ordinary compare/result disposition not settled")
            task,=[r["task_id"] for r in self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]]
            path="/api/tasks/"+task
            detail=self.api.request(path)
            self.assertEqual(detail["state"],"complete" if succeed else "failed")
            self.assertEqual(detail["instruction"],query)
            self.assertEqual([(url,status) for m,url,status in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201), *[(path+"/files",200)]*len(items)])
            return task,path,detail

    def export(self,path):
        with closing(HTTPConnection("127.0.0.1",self.srv.server_port,timeout=6)) as conn:
            conn.request("GET",path+"/result.md");res=conn.getresponse()
            return res.status,res.read()

    def test_only_explicit_compare_plan_sends_then_each_original_type_is_bound(self):
        a,b,items,model=self.setup()
        with self.observe() as traffic:
            self.b.act("window.localReads=0;for(const name of ['arrayBuffer','text','stream','slice']){const original=Blob.prototype[name];if(original)Blob.prototype[name]=function(...args){window.localReads++;return original.apply(this,args)}};"
                       "for(const name of ['readAsArrayBuffer','readAsText','readAsDataURL','readAsBinaryString']){const original=FileReader.prototype[name];if(original)FileReader.prototype[name]=function(...args){window.localReads++;return original.apply(this,args)}}")
            self.b.expect(EXAMPLE+"&&!"+EXAMPLE+".hidden&&!"+EXAMPLE+".disabled",
                          "explicit comparison operation has no discoverable separate example")
            self.b.act(EXAMPLE+".focus()");keypress(self.b,0xff0d)
            self.b.expect("$('prompt').value.includes('逐份比较')&&$('prompt').value.includes('原文字面及原始类型')",
                          "comparison example changed to a different operation")
            self.b.act("$('prompt').value="+json.dumps(NATURAL)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));"+OPEN+".click()")
            self.b.expect(PREVIEW+".textContent==="+json.dumps(EQUAL)+"&&"+EQUAL_MODE+".getAttribute('aria-pressed')==='true'&&"+
                          COMPARE_MODE+".getAttribute('aria-pressed')==='false'","natural lookup default changed implicitly")
            self.b.expect("document.documentElement.scrollWidth<=innerWidth&&Array.from(document.querySelectorAll('#chatRelationPlanPane textarea,#chatRelationPlanPane button')).every(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.left>=0&&r.right<=innerWidth})",
                          "comparison choice overflowed real 390px viewport")
            self.b.act(COMPARE_MODE+".focus()");keypress(self.b,0xff0d)
            self.b.expect(PREVIEW+".textContent==="+json.dumps(COMPARE)+"&&"+COMPARE_MODE+".getAttribute('aria-pressed')==='true'&&"+
                          "$('prompt').value==="+json.dumps(NATURAL)+"&&$('send').disabled",
                          "explicit compare selected without a correct local preview")
            self.b.act(EQUAL_MODE+".click()")
            self.b.expect(PREVIEW+".textContent==="+json.dumps(EQUAL),"explicit return to equality changed its old bytes")
            self.b.act(COMPARE_MODE+".click();window.oldMode="+COMPARE_MODE+".onclick;$('chatRelationPlanCancel').click();"+OPEN+".click();window.oldMode()")
            self.b.expect(PREVIEW+".textContent==="+json.dumps(EQUAL)+"&&"+COMPARE_MODE+".getAttribute('aria-pressed')==='false'",
                          "cancel/reopen or stale mode callback retained an old comparison choice")
            self.b.act(COMPARE_MODE+".click();"+ADOPT+".click()")
            self.b.expect(PANE+".hidden&&$('prompt').value==="+json.dumps(COMPARE)+"&&!$('send').disabled&&"+
                          "$('chatFiles').children.length===4&&window.localReads===0",
                          "explicit adoption did not only fill the matching draft")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"],[])
        task,path,detail=self.send(a,items,COMPARE,succeed=True)
        result=detail["result"]
        self.assertEqual(result["files"],[{"filename":n,"sha256":h} for n,_,h in items])
        self.assertEqual(result["mode"],"literal-fields")
        self.assertTrue(result["text"].startswith("已逐份比较原文关系 · 4 份附件"))
        for token in ("字面值：不一致；原始类型：不一致。","TXT 第 3 行",'实体 A17 / 值 B17："1"〔原文类型：数值（未格式化）〕',
                      '实体 A19 / 值 B19："1"〔原文类型：布尔值（1 = TRUE）〕',
                      '实体 A24 / 值 B24："2026-04-06"〔原文类型：日期（未格式化）〕',
                      "不判断实际情况、单位或哪个版本有效"):
            self.assertIn(token,result["text"])
        self.assertNotIn(OTHER,result["text"])
        self.b.expect(REPORT+".textContent==="+json.dumps(result["text"])+"&&"+ACTIONS+".length===4&&"+
                      "!document.querySelector('[data-inline-relation-open]')","compare result has no separate per-slot exact actions")
        code,raw=self.export(path);self.assertEqual(code,200);self.assertIn("布尔值（1 = TRUE）".encode(),raw)
        seen=[];bad=True;original=Handler.reply
        def reply(h,status,body,html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent","") and h.command=="POST":
                seen.append((h.path,status))
                if status==200 and bad and h.path==path+"/sources/1/relation-compare":
                    body={**body,"cell_type":"boolean"} # same raw 1 is not the same original type
            return original(h,status,body,html)
        with patch.object(Handler,"reply",reply):
            self.b.act(ACTIONS+"[1].focus()");keypress(self.b,0xff0d)
            self.b.expect(VALUE+".hidden&&"+STATUS+".textContent.includes('无法核对')","same-text wrong type receipt was painted")
            bad=False;keypress(self.b,0xff0d)
            self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：1〔数值（未格式化）〕')","numeric original type not retained")
            keypress(self.b,0xff1b)
            self.b.expect(document_active(ACTIONS+"[1]"),"Escape did not restore the exact numeric source button")
            self.b.act(ACTIONS+"[2].focus()");keypress(self.b,0xff0d)
            self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：1〔布尔值（1 = TRUE）〕')",
                          "boolean raw 1 was mistaken for numeric 1")
            self.b.act(ACTIONS+"[3].focus()");keypress(self.b,0xff0d)
            self.b.expect("!"+VALUE+".hidden&&"+VALUE+".textContent.includes('原文值：2026-04-06〔日期（未格式化）〕')",
                          "date origin type missing")
        self.assertEqual(seen,[(path+"/sources/1/relation-compare",200)]*2+
                         [(path+"/sources/2/relation-compare",200),(path+"/sources/3/relation-compare",200)])
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_equal_literal_differing_type_remains_a_distinct_report(self):
        a,b,items,model=self.setup(short=True)
        task,path,detail=self.send(a,items,COMPARE.replace("4份","2份"),succeed=True)
        self.assertIn("字面值：一致；原始类型：不一致。",detail["result"]["text"])
        self.b.expect(REPORT+".textContent.includes('字面值：一致；原始类型：不一致。')&&"+ACTIONS+".length===2",
                      "equal raw literals were silently type-normalized")
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def text_types(self,*,different):
        a,b,items,model=self.setup(text_diff=different,text_same=not different)
        task,path,detail=self.send(a,items,COMPARE.replace("4份","2份"),succeed=True)
        summary="字面值："+("不一致" if different else "一致")+"；原始类型：一致。"
        self.assertIn(summary,detail["result"]["text"])
        self.b.expect(REPORT+".textContent.includes("+json.dumps(summary)+")&&"+ACTIONS+".length===2",
                      "comparison summary did not distinguish independent value and type equality")
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_different_literals_with_same_original_type(self):
        self.text_types(different=True)

    def test_explicit_compare_of_identical_literals_and_types(self):
        self.text_types(different=False)

    def refused(self,*,strict):
        a,b,items,model=self.setup(short=True,missing=not strict)
        query=(EQUAL if strict else COMPARE).replace("4份","2份")
        task,path,detail=self.send(a,items,query,succeed=False)
        self.assertIsNone(detail["result"])
        self.b.expect("!"+REPORT+"&&"+ACTIONS+".length===0&&"+CARD+".textContent.includes('未完成')&&"+
                      "!"+CARD+".textContent.includes('已逐份比较原文关系')",
                      "failed or strict-equality query was repurposed as comparison/partial answer")
        self.assertEqual(self.export(path)[0],409);model.assert_not_called()

    def test_absent_entity_equal_other_value_still_refuses(self):
        self.refused(strict=False)

    def test_strict_equality_is_not_automatically_changed_to_compare(self):
        self.refused(strict=True)


def document_active(selector):
    return "document.activeElement==="+selector


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="RelationCompareWebKit",verbosity=2)
