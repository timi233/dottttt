"""Explicit relation comparison: fresh complete-bound originals and real HTTP.

No external model, original file paths, historical test material or device.
"""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from attachment_row_witness import (
    RowWitnessPlan, RowComparisonPlan, build_row_relation_comparison_query,
    derive_row_witness, derive_row_comparison,
)
from test_attachment_typed_field import book_xml, cols, src, typed_row
import test_chat_attachment_batches as chat_fixture
from test_task_alerts import running_service

HEADER = ("样件代码", "留存量")
ENTITY, OTHER = "Juniper-57", "Sequoia-38"
COMPARISON = f"逐份比较这5份附件中「{HEADER[0]}」为「{ENTITY}」的「{HEADER[1]}」原文字面及原始类型"
EQUALITY = f"逐份核对这5份附件中「{HEADER[0]}」为「{ENTITY}」的「{HEADER[1]}」原文值"
NEW_MARKER = "typed_inline_relation_compare"
OLD_MARKER = "typed_inline_relation"


def tsv(*rows, name="样件登记.txt", header=HEADER):
    return src(name,b"\xef\xbb\xbf" + "\r\n".join("\t".join(row) for row in (header,*rows)).encode())


def workbook(row,kind,value,*,entity=ENTITY,extra="",name="同名清单.xlsx"):
    target = cols(row,entity,value) if kind=="text" else typed_row(row,entity,kind,value)
    _,raw,_=book_xml(cols(1,*HEADER)+target+cols(row+2,OTHER,"UNRELATED")+extra)
    return src(name,raw)


def originals():
    # Literal 1 appears three times under mutually different original types.
    # A fourth source is text 2 and a fifth is an unformatted date literal.
    return (tsv((ENTITY,"1"),(OTHER,"UNRELATED")),
            workbook(7,"n","1"),workbook(9,"b","1"),
            workbook(11,"text","2"),workbook(13,"d","2026-07-18"))


def selection(row,kind,*,fmt="xlsx",region="项目",**changes):
    return {"format":fmt,"region":region,"row":row,"entity_field":HEADER[0],
            "entity":ENTITY,"target_field":HEADER[1],"cell_type":kind,**changes}


class ComparisonHTTP(TestCase):
    call=chat_fixture.ChatAttachmentBatchTests.call
    thread=chat_fixture.ChatAttachmentBatchTests.thread
    links=chat_fixture.ChatAttachmentBatchTests.links

    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory()))/"compare.sqlite"
        self.enterContext(patch("server.ask_model",side_effect=AssertionError("no inference")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no egress")))
        self.items=originals()

    def counts(self):
        tables=("batches","files","outbox","workbench_tasks","workbench_chat_batch_requests",
                "workbench_chat_task_links","assistant_task_alerts","native_attachment_reservations",
                "workbench_mobile_literal_results")
        with closing(sqlite3.connect(self.db)) as d:
            return tuple(d.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in tables)

    def payload(self,items,question):
        return {"request_id":uuid4().hex,"instruction":question,"expected":len(items),
                "files":[{"filename":n,"sha256":h} for n,_,h in items]}

    def start(self,port,items=None,question=COMPARISON):
        items=self.items if items is None else items
        thread=self.thread(port)
        body=self.payload(items,question)
        path=f"/api/assistant/threads/{thread}/attachment-batches"
        status,receipt=self.call(port,path,body)
        self.assertEqual(status,201,receipt)
        self.assertEqual(self.call(port,path,body),(200,receipt))
        task="/api/tasks/"+receipt["batch_id"]
        for i,(n,raw,_) in enumerate(items):
            status,response=self.call(port,task+"/files",
                {"event_id":f"{body['request_id']}:{i}","filename":n,"data":b64encode(raw).decode()})
            self.assertEqual(status,200,response)
            if i+1<len(items):
                self.assertEqual((response["state"],response["result"]),("collecting",None))
        limit=monotonic()+5
        while monotonic()<limit:
            status,result=self.call(port,task)
            self.assertEqual(status,200,result)
            if result["state"] in ("complete","failed"):
                return task,thread,result
            sleep(.02)
        self.fail("worker failed to settle")

    def get_proof(self,port,task,slot,row,kind,value,fmt="xlsx",region="项目"):
        result=self.call(port,task+f"/sources/{slot-1}/relation-compare",selection(row,kind,fmt=fmt,region=region))
        n,_,d=self.items[slot-1]
        scope=sha256(json.dumps(["row-witness-compare-v1",sha256(COMPARISON.encode()).hexdigest(),
                 tuple((n,h) for n,_,h in self.items)],ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()
        ref=lambda pos,col: {"format":fmt,"region":region,"row":pos,"column":col}
        self.assertEqual(result,(200,{"kind":"row-witness-compare","task_id":task.rsplit("/",1)[-1],
             "attachment":slot,"filename":n,"sha256":d,"scope_sha256":scope,
             "entity_field":HEADER[0],"entity":ENTITY,"target_field":HEADER[1],
             "value":value,"cell_type":kind,"context_refs":[ref(1,1),ref(1,2),ref(row,1)],
             "value_anchor":ref(row,2)}))
        return result

    def all_proofs(self,port,task):
        return [self.get_proof(port,task,1,2,"text","1","txt",None),
                self.get_proof(port,task,2,7,"number","1"),
                self.get_proof(port,task,3,9,"boolean","1"),
                self.get_proof(port,task,4,11,"text","2"),
                self.get_proof(port,task,5,13,"date","2026-07-18")]

    def test_actual_complete_values_types_physical_rows_same_name_cold_restart(self):
        with running_service(self.db) as port:
            task,thread,done=self.start(port)
            self.assertEqual(done["state"],"complete",done)
            result=done["result"]
            self.assertEqual(result.keys(),{"mode","text","files"})
            self.assertEqual(result["mode"],"literal-fields")
            for piece in ("已逐份比较原文关系 · 5 份附件",ENTITY,"字面值：不一致；原始类型：不一致。",
                          'TXT 第 2 行（表头第 1 行，实体第 1 列 / 值第 2 列）："1"〔原文类型：文本〕',
                          '实体 A7 / 值 B7："1"〔原文类型：数值（未格式化）〕',
                          '实体 A9 / 值 B9："1"〔原文类型：布尔值（1 = TRUE）〕',
                          '实体 A11 / 值 B11："2"〔原文类型：文本〕',
                          '实体 A13 / 值 B13："2026-07-18"〔原文类型：日期（未格式化）〕',
                          "不判断实际情况、单位或哪个版本有效。未调用模型。"):
                self.assertIn(piece,result["text"])
            for excluded in ("UNRELATED",OTHER,NEW_MARKER,OLD_MARKER):
                self.assertNotIn(excluded,result["text"])
            self.assertEqual(self.links(port,thread),[{"task_id":task.split("/")[-1],"state":"complete","inline":True}])
            md=self.call(port,task+"/result.md")
            self.assertEqual(md[0],200)
            self.assertIn(result["text"].encode(),md[1])
            self.assertNotIn(NEW_MARKER.encode(),md[1])
            expected=self.all_proofs(port,task)
            # All four workbooks share a filename. Wrong same-value row,
            # original type, sheet, scope and old endpoint never suffice.
            path=task+"/sources/1/relation-compare"
            for wrong in (selection(9,"number"),selection(7,"text"),selection(True,"number"),
                          selection(7,"number",region="不存在"),selection(7,"number",entity=OTHER),
                          selection(7,"number",target_field="别的列"),{**selection(7,"number"),"extra":"x"}):
                code,body=self.call(port,path,wrong)
                self.assertIn(code,(400,404,409))
                self.assertEqual(set(body),{"error"})
                self.assertNotIn(ENTITY,body["error"])
            self.assertEqual(self.call(port,path,selection(7,"number"),origin=False)[0],403)
            self.assertEqual(self.call(port,path)[0],404)
            self.assertEqual(self.call(port,task+"/sources/1/relation",selection(7,"number"))[0],404)
            self.assertEqual(self.call(port,task+"/sources/0",{})[0],200)
            self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],200)
            before=self.counts()
            self.assertEqual(before[-2:],(0,0))
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),md)
            self.assertEqual(self.all_proofs(port,task),expected)
            self.assertEqual(self.counts(),before)

    def test_old_equality_unchanged_strict_refusal_and_separate_compare_receipts(self):
        equal_items=(tsv((ENTITY,"1"),(OTHER,"UNRELATED")),workbook(7,"text","1"),
                     workbook(9,"text","1"),workbook(11,"text","1"),workbook(13,"text","1"))
        with running_service(self.db) as port:
            equality,_,status=self.start(port,equal_items,EQUALITY)
            self.assertEqual(status["state"],"complete")
            original=status["result"]
            eqmd=self.call(port,equality+"/result.md")
            eqproof=self.call(port,equality+"/sources/1/relation",selection(7,"text"))
            self.assertEqual(eqproof[0],200)
            self.assertEqual(self.call(port,equality+"/sources/1/relation-compare",selection(7,"text"))[0],404)
            with closing(sqlite3.connect(self.db)) as db:
                key=equality.split("/")[-1]
                saved,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
                receipt=json.loads(saved)
                self.assertEqual(receipt.keys(),{"mode","text","files",OLD_MARKER})
                self.assertEqual(receipt["text"],original["text"])
            # The same fully present conflicted originals are still refused
            # by the *old* equality instruction, never comparison automatically.
            _,_,refusal=self.start(port,self.items,EQUALITY)
            self.assertEqual((refusal["state"],refusal["result"]),("failed",None))
            self.assertIn("原始类型一致",refusal["error"])
            compared,_,done=self.start(port,equal_items,COMPARISON)
            self.assertEqual(done["state"],"complete")
            self.assertIn("字面值：一致；原始类型：一致。",done["result"]["text"])
            comp_proof=self.call(port,compared+"/sources/1/relation-compare",selection(7,"text"))
            self.assertEqual(comp_proof[0],200)
            self.assertNotEqual(comp_proof[1]["scope_sha256"],eqproof[1]["scope_sha256"])
            self.assertEqual(self.call(port,compared+"/sources/1/relation",selection(7,"text"))[0],404)
            self.assertEqual(self.call(port,equality)[1]["result"],original)
            self.assertEqual(self.call(port,equality+"/result.md"),eqmd)
            self.assertEqual(self.call(port,equality+"/sources/1/relation",selection(7,"text")),eqproof)
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,equality)[1]["result"],original)
            self.assertEqual(self.call(port,equality+"/result.md"),eqmd)
            self.assertEqual(self.call(port,equality+"/sources/1/relation",selection(7,"text")),eqproof)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()[0],saved)

    def test_no_partial_values_invalid_inputs_and_manual_no_admission(self):
        with running_service(self.db,model="never-use-model") as port:
            owner=self.thread(port)
            path=f"/api/assistant/threads/{owner}/attachment-batches"
            before=self.counts()
            for invalid in (self.payload(self.items[:4],COMPARISON),
                            self.payload((self.items[0],*self.items[1:4],self.items[1]),COMPARISON),
                            self.payload((self.items[0],*self.items[1:4],src("not-supported.docx",b"no")),COMPARISON),
                            self.payload(self.items,COMPARISON.replace("这5份","这9份"))):
                self.assertEqual(self.call(port,path,invalid)[0],400)
            self.assertEqual(self.call(port,"/api/tasks",{"instruction":COMPARISON,"expected":5})[0],400)
            self.assertEqual(self.counts(),before)
            a,_,c,d,e=self.items
            for bad in (workbook(7,"text","Z",entity="Wrong-only"),
                        workbook(7,"text","Z",extra=cols(8,ENTITY,"Z")),
                        workbook(7,"text","",entity=ENTITY),
                        workbook(7,"n","1",extra=cols(8,"","Z"))):
                task,_,state=self.start(port,(a,bad,c,d,e))
                self.assertEqual((state["state"],state["result"]),("failed",None),state)
                self.assertIn("未给出部分值",state["error"])
                self.assertNotIn(ENTITY,state["error"])
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
                self.assertEqual(self.call(port,task+"/sources/2/relation-compare",selection(9,"boolean"))[0],409)

    def test_corrupt_sibling_qsha_marker_mode_and_cross_task_receipt_fail_closed(self):
        with running_service(self.db) as port:
            task,_,status=self.start(port)
            key=task.split("/")[-1]
            old_md=self.call(port,task+"/result.md")
            another,_,other_state=self.start(port)
            with closing(sqlite3.connect(self.db)) as db:
                saved,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
                other_saved,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(another.split("/")[-1],)).fetchone()
                reg,=db.execute("SELECT instruction_sha256 FROM workbench_chat_batch_requests WHERE batch_id=?",(key,)).fetchone()
                seq,raw=db.execute("SELECT seq,content FROM files WHERE batch_id=? ORDER BY seq LIMIT 1",(key,)).fetchone()
            no_marker=json.loads(saved);no_marker.pop(NEW_MARKER)
            wrong_marker=json.loads(saved);wrong_marker[OLD_MARKER]=wrong_marker.pop(NEW_MARKER)
            relabeled={**no_marker,"mode":"offline","text":no_marker["text"].split("\n",1)[1]}
            fake_withheld={**relabeled,"mode":"attachment-withheld"}
            copied=json.loads(saved);copied[NEW_MARKER]=json.loads(other_saved)[NEW_MARKER]
            fake_value=json.loads(saved);fake_value["text"]=fake_value["text"].replace('"2"〔','"99"〔')
            queries=[]
            for forged in (no_marker,wrong_marker,relabeled,fake_withheld,copied,fake_value):
                queries.append((("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(forged,ensure_ascii=False),key)),
                                ("UPDATE workbench_tasks SET result=? WHERE id=?",(saved,key))))
            queries.extend(((
                ("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",("0"*64,key)),
                ("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",(reg,key))
            ),(
                ("UPDATE files SET content=? WHERE seq=?",(raw.replace(b"Juniper",b"Private"),seq)),
                ("UPDATE files SET content=? WHERE seq=?",(raw,seq))
            )))
            for corrupt,restore in queries:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute(*corrupt)
                try:
                    state=self.call(port,task)[1]
                    self.assertEqual((state["state"],state["result"]),("failed",None))
                    self.assertEqual(self.call(port,task+"/result.md")[0],409)
                    self.assertEqual(self.call(port,task+"/sources/0",{})[0],409)
                    self.assertEqual(self.call(port,task+"/sources/2/download",{})[0],409)
                    self.assertEqual(self.call(port,task+"/sources/2/relation-compare",selection(9,"boolean"))[0],409)
                finally:
                    with closing(sqlite3.connect(self.db)) as db,db:
                        db.execute(*restore)
                self.assertEqual(self.call(port,task)[1]["result"],status["result"])
                self.assertEqual(self.call(port,task+"/result.md"),old_md)
            self.assertEqual(self.call(port,another)[1]["result"],other_state["result"])


class PureComparison(TestCase):
    def test_independent_proof_explicit_builder_and_different_types(self):
        items=originals()
        pins=tuple((n,d) for n,_,d in items)
        q=COMPARISON.encode()
        witness=derive_row_comparison(q,items,sealed_manifest=pins,question_sha256=sha256(q).hexdigest())
        self.assertIsNotNone(witness)
        self.assertEqual([(r.value,r.cell_type,r.record.value_anchor.row) for r in witness.rows],
                         [("1","text",2),("1","number",7),("1","boolean",9),("2","text",11),("2026-07-18","date",13)])
        self.assertFalse(witness.same_literal)
        self.assertFalse(witness.same_type)
        self.assertIsNone(RowWitnessPlan.parse(COMPARISON))
        self.assertIsNone(RowComparisonPlan.parse(EQUALITY))
        self.assertIsNone(derive_row_witness(q,items,sealed_manifest=pins,question_sha256=sha256(q).hexdigest()))
        self.assertIsNone(derive_row_comparison(q,items,sealed_manifest=pins,question_sha256="0"*64))
        self.assertIsNone(derive_row_comparison(q,items[:-1],sealed_manifest=pins,question_sha256=sha256(q).hexdigest()))
        candidate={"schema":"relation-plan-proposal/1","entity_field":HEADER[0],"entity":ENTITY,"target_field":HEADER[1]}
        self.assertEqual(build_row_relation_comparison_query(candidate,5),COMPARISON)
        self.assertIsNone(build_row_relation_comparison_query({**candidate,"mode":"compare"},5))
        self.assertIsNone(build_row_relation_comparison_query(candidate,True))

    def test_same_raw_literal_different_types_and_different_raw_literal_same_type(self):
        question=COMPARISON.replace("这5份","这2份").encode()
        for other,expected in ((workbook(7,"n","1"),(True,False)),
                               (workbook(7,"text","02"),(False,True)),
                               (workbook(7,"b","0"),(False,False)),
                               (workbook(7,"text","1"),(True,True))):
            orig=(tsv((ENTITY,"1"),(OTHER,"NON_TARGET")),other)
            pins=tuple((n,d) for n,_,d in orig)
            proof=derive_row_comparison(question,orig,sealed_manifest=pins,question_sha256=sha256(question).hexdigest())
            self.assertIsNotNone(proof)
            self.assertEqual((proof.same_literal,proof.same_type),expected)
