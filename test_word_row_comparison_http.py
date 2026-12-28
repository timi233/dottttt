"""New relation comparison Word-table admission/proof, fresh stock synthetic originals."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from attachment_row_witness import (
    RowComparisonPlan, derive_row_comparison, is_relation_word_table, row_comparison_batch,
)
from attachment_typed_field import is_field_table
from test_attachment_typed_field import src,book_xml,cols,typed_row
import test_chat_attachment_batches as fixture
from test_task_alerts import running_httpd,running_service
from server import Problem
from openqa_publication import withhold_attachment_draft
from test_word_table_offline_field import DOCX_AVAILABLE,stock_table

HEADER=("工件代号","封存量")
ENTITY="Spruce-86"
OTHER="Other-51"


def question(count, *, comparison=True, entity=ENTITY):
    return (f"逐份比较这{count}份附件中「{HEADER[0]}」为「{entity}」的「{HEADER[1]}」原文字面及原始类型"
            if comparison else f"逐份核对这{count}份附件中「{HEADER[0]}」为「{entity}」的「{HEADER[1]}」原文值")


def txt():
    return src("合成登记.txt",b"\xef\xbb\xbf"+
               f"{HEADER[0]}\t{HEADER[1]}\r\n{ENTITY}\t8\r\n{OTHER}\t8".encode())


def word(*groups,tweak=None):
    return src("同名记录.docx",stock_table(*groups,tweak=tweak))


def workbook():
    _,raw,_=book_xml(cols(1,*HEADER)+typed_row(7,ENTITY,"n","8")+cols(9,OTHER,"8"))
    return src("同名记录.xlsx",raw)


def material():
    return (txt(),word((HEADER,("Distractor-1","008")),
                       (HEADER,("Distractor-2","008"),(ENTITY,"008"),(OTHER,"008"))),
            word((HEADER,(ENTITY,"9"),(OTHER,"9"))),workbook())


def pick(table,row,**changes):
    return {"format":"docx","region":table,"row":row,"entity_field":HEADER[0],
            "entity":ENTITY,"target_field":HEADER[1],"cell_type":"text",**changes}


@skipUnless(DOCX_AVAILABLE,"pinned stock Word writer unavailable")
class WordComparisonHTTP(TestCase):
    call=fixture.ChatAttachmentBatchTests.call
    thread=fixture.ChatAttachmentBatchTests.thread
    links=fixture.ChatAttachmentBatchTests.links

    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory()))/"word-compare.sqlite"
        self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no provider")))
        self.items=material()

    def counts(self):
        tables=("batches","files","outbox","workbench_tasks","workbench_chat_batch_requests",
                "workbench_chat_task_links","assistant_task_alerts","native_attachment_reservations",
                "workbench_mobile_literal_results")
        with closing(sqlite3.connect(self.db)) as db:
            return tuple(db.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in tables)

    def register(self,port,items,query):
        owner=self.thread(port)
        rid=uuid4().hex
        data={"request_id":rid,"instruction":query,"expected":len(items),
              "files":[{"filename":n,"sha256":d} for n,_,d in items]}
        code,result=self.call(port,f"/api/assistant/threads/{owner}/attachment-batches",data)
        return owner,rid,code,result,data

    def upload(self,port,task,rid,index,original):
        n,b,_=original
        return self.call(port,task+"/files",{"event_id":f"{rid}:{index}","filename":n,
                                             "data":b64encode(b).decode()})

    def finish(self,port,task):
        until=monotonic()+5
        while monotonic()<until:
            code,status=self.call(port,task)
            self.assertEqual(code,200)
            if status["state"] in ("complete","failed"):
                return status
            sleep(.02)
        self.fail("actual Word comparison worker did not settle")

    def start(self,port,items=None):
        items=self.items if items is None else items
        owner,rid,code,receipt,body=self.register(port,items,question(len(items)))
        self.assertEqual(code,201,receipt)
        self.assertEqual(self.call(port,f"/api/assistant/threads/{owner}/attachment-batches",body),(200,receipt))
        task="/api/tasks/"+receipt["batch_id"]
        for i,original in enumerate(items):
            code,result=self.upload(port,task,rid,i,original)
            self.assertEqual(code,200,result)
            if i<len(items)-1:
                self.assertEqual((result["state"],result["result"]),("collecting",None))
        return task,self.finish(port,task)

    def proof(self,port,task,slot,table,row,value):
        result=self.call(port,task+f"/sources/{slot-1}/relation-compare",pick(table,row))
        n,_,digest=self.items[slot-1]
        scope=sha256(json.dumps(["row-witness-compare-v1",sha256(question(len(self.items)).encode()).hexdigest(),
                           tuple((n,h) for n,_,h in self.items)],ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()
        ref=lambda r,c: {"format":"docx","region":table,"row":r,"column":c}
        self.assertEqual(result,(200,{"kind":"row-witness-compare","task_id":task.rsplit("/",1)[-1],
            "attachment":slot,"filename":n,"sha256":digest,"scope_sha256":scope,
            "entity_field":HEADER[0],"entity":ENTITY,"target_field":HEADER[1],"value":value,
            "cell_type":"text","context_refs":[ref(1,1),ref(1,2),ref(row,1)],"value_anchor":ref(row,2)}))
        return result

    def test_real_three_formats_two_same_name_Word_slot_report_source_export_restart(self):
        with running_service(self.db) as port:
            task,done=self.start(port)
            self.assertEqual(done["state"],"complete",done)
            result=done["result"]
            self.assertEqual(result.keys(),{"mode","files","text"})
            self.assertEqual(result["mode"],"literal-fields")
            for piece in ("字面值：不一致；原始类型：不一致。",ENTITY,
                    '附件 2 · "同名记录.docx" · 正文第 2 张表 · 表头第 1 行 · 实体第 3 行第 1 列 / 值第 3 行第 2 列："008"〔原文类型：文本〕',
                    '附件 3 · "同名记录.docx" · 正文第 1 张表 · 表头第 1 行 · 实体第 2 行第 1 列 / 值第 2 行第 2 列："9"〔原文类型：文本〕',
                    "未调用模型"):
                self.assertIn(piece,result["text"])
            for excluded in ("Distractor-1","Distractor-2",OTHER,"typed_inline_relation_compare"):
                self.assertNotIn(excluded,result["text"])
            expected=[self.proof(port,task,2,2,3,"008"),self.proof(port,task,3,1,2,"9")]
            markdown=self.call(port,task+"/result.md")
            self.assertEqual(markdown[0],200)
            self.assertIn(result["text"].encode(),markdown[1])
            path=task+"/sources/1/relation-compare"
            for bad in (pick(1,2),pick(2,2),pick(2,4),pick(True,3),pick(2,True),pick("2",3),
                        pick(2,3,cell_type="number"),pick(2,3,entity=OTHER),
                        pick(129,3),pick(2,129),{**pick(2,3),"column":1}):
                code,error=self.call(port,path,bad)
                self.assertIn(code,(400,404,409))
                self.assertEqual(error.keys(),{"error"})
                self.assertNotIn(ENTITY,error["error"])
            self.assertEqual(self.call(port,path,pick(2,3),origin=False)[0],403)
            self.assertEqual(self.call(port,path)[0],404)
            # No generic Word preview, raw document, old field-row or equality projection.
            for suffix,payload in (("",{}),("/download",{}),("/row",{"field":HEADER[1],"table":2,"row":3}),
                                   ("/relation",pick(2,3))):
                self.assertIn(self.call(port,task+"/sources/1"+suffix,payload)[0],(400,404,409,415))
            before=self.counts()
            self.assertEqual(before[-2:],(0,0))
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),markdown)
            self.assertEqual([self.proof(port,task,2,2,3,"008"),self.proof(port,task,3,1,2,"9")],expected)
            self.assertEqual(self.counts(),before)

    def test_named_Word_upload_requires_exact_registration_and_no_old_equality_expansion(self):
        a,b,_,c=self.items
        with running_service(self.db,model="never-call") as port:
            owner=self.thread(port)
            path=f"/api/assistant/threads/{owner}/attachment-batches"
            before=self.counts()
            for items,q in (((a,b,c),question(3,comparison=False)),((b,self.items[2]),question(2)),
                            ((a,b,c),question(2))):
                req={"request_id":uuid4().hex,"instruction":q,"expected":len(items),
                     "files":[{"filename":n,"sha256":d} for n,_,d in items]}
                self.assertEqual(self.call(port,path,req)[0],400)
            self.assertEqual(self.call(port,"/api/tasks",{"instruction":question(3),"expected":3})[0],400)
            self.assertEqual(self.counts(),before)
            # A registered old generic field question still cannot use the
            # newly admitted named relation table merely by having a task link.
            _,rid,code,reg,_=self.register(port,(a,b,c),"核对这些合成资料")
            self.assertEqual(code,201)
            task="/api/tasks/"+reg["batch_id"]
            self.assertEqual(self.upload(port,task,rid,0,a)[0],200)
            self.assertEqual(self.upload(port,task,rid,1,b)[0],400)
            self.assertEqual(self.call(port,task)[1]["ready"],1)
            # Old manual path is likewise unable to receive named stock tables.
            code,row=self.call(port,"/api/tasks",{"instruction":"普通核对","expected":1})
            self.assertEqual(code,201)
            self.assertEqual(self.upload(port,"/api/tasks/"+row["batch_id"],uuid4().hex,0,b)[0],400)

            for variant in ("qsha","link"):
                _,rid,code,reg,_=self.register(port,(a,b,c),question(3))
                self.assertEqual(code,201)
                task="/api/tasks/"+reg["batch_id"]
                self.assertEqual(self.upload(port,task,rid,0,a)[0],200)
                sid=reg["batch_id"]
                with closing(sqlite3.connect(self.db)) as db,db:
                    if variant=="qsha":
                        db.execute("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",("0"*64,sid))
                    else:
                        other=self.thread(port)
                        db.execute("UPDATE workbench_chat_task_links SET assistant_thread_id=? WHERE task_id=?",(other,sid))
                before=self.counts()
                self.assertEqual(self.upload(port,task,rid,1,b)[0],400)
                self.assertEqual(self.counts(),before)
                self.assertEqual(self.call(port,task)[1]["ready"],1)

    def test_strict_named_Word_shape_and_actual_bad_uploads_no_partial(self):
        a,_,_,c=self.items
        base=(HEADER,(ENTITY,"008"))
        wrong_header=word((("随机列","另一列"),(ENTITY,"008")))
        duplicate=word(base,(HEADER,(ENTITY,"008")))
        missing=word((HEADER,(OTHER,"008")))
        merged=word(base,tweak=lambda doc:doc.tables[0].cell(1,0).merge(doc.tables[0].cell(1,1)))
        hidden=word(base,tweak=lambda doc:setattr(doc.tables[0].cell(1,1).paragraphs[0].runs[0].font,"hidden",True))
        nested=word(base,tweak=lambda doc:doc.tables[0].cell(1,1).add_table(rows=1,cols=2))
        mixed_style=word(base,tweak=lambda doc:setattr(doc.tables[0],"style","Table Grid"))
        mixed_body=word(base,tweak=lambda doc:doc.add_paragraph("unsupported extra body"))
        empty=word((HEADER,(ENTITY,"")))
        different_headers=word(base,(("列甲","列乙"),(OTHER,"9")))
        plan=RowComparisonPlan.parse(question(3))
        self.assertTrue(is_relation_word_table(missing[0],missing[1]))
        self.assertFalse(is_relation_word_table(missing[0],missing[1],plan=plan))
        self.assertTrue(is_relation_word_table(wrong_header[0],wrong_header[1]))
        self.assertFalse(is_relation_word_table(wrong_header[0],wrong_header[1],plan=plan))
        good=self.items[1]
        self.assertTrue(is_relation_word_table(good[0],good[1],plan=plan))
        self.assertFalse(is_field_table(good[0],good[1]))  # no expansion of legacy intake
        for bad in (duplicate,merged,hidden,nested,mixed_style,mixed_body,empty,different_headers):
            self.assertFalse(is_relation_word_table(bad[0],bad[1]))
            self.assertFalse(is_relation_word_table(bad[0],bad[1],plan=plan))
        with running_service(self.db) as port:
            for bad in (wrong_header,duplicate,missing,merged,hidden,nested,mixed_style,mixed_body,empty,different_headers):
                _,rid,code,reg,_=self.register(port,(a,bad,c),question(3))
                self.assertEqual(code,201)
                task="/api/tasks/"+reg["batch_id"]
                self.assertEqual(self.upload(port,task,rid,0,a)[0],200)
                before=self.counts()
                self.assertEqual(self.upload(port,task,rid,1,bad)[0],400)
                self.assertEqual(self.counts(),before)
                state=self.call(port,task)[1]
                self.assertEqual((state["state"],state["ready"],state["result"]),("collecting",1,None))
                self.assertEqual(self.call(port,task+"/result.md")[0],409)

    def test_sibling_Word_damage_denies_any_comparison_egress_and_restore(self):
        with running_service(self.db) as port:
            task,done=self.start(port)
            key=task.split("/")[-1]
            md=self.call(port,task+"/result.md")
            with closing(sqlite3.connect(self.db)) as db:
                seq,original=db.execute("SELECT seq,content FROM files WHERE batch_id=? ORDER BY seq LIMIT 1 OFFSET 2",(key,)).fetchone()
            with closing(sqlite3.connect(self.db)) as db,db:
                db.execute("UPDATE files SET content=? WHERE seq=?",(original+b"!",seq))
            try:
                state=self.call(port,task)[1]
                self.assertEqual((state["state"],state["result"]),("failed",None))
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
                self.assertEqual(self.call(port,task+"/sources/0",{})[0],409)
                self.assertEqual(self.call(port,task+"/sources/3/download",{})[0],409)
                self.assertEqual(self.call(port,task+"/sources/1/relation-compare",pick(2,3))[0],409)
            finally:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute("UPDATE files SET content=? WHERE seq=?",(original,seq))
            self.assertEqual(self.call(port,task)[1]["result"],done["result"])
            self.assertEqual(self.call(port,task+"/result.md"),md)
            self.proof(port,task,2,2,3,"008")

    def test_malformed_docx_suffix_can_register_but_cannot_be_received(self):
        # Registration knows only names/digests, not raw bytes. Word is now
        # an allowed comparison format, so malformed contents are rejected
        # at the existing upload boundary, never queued or partly reported.
        a,_,_,c=self.items
        bad=src("not-supported.docx",b"no")
        self.assertFalse(is_relation_word_table(bad[0],bad[1]))
        with running_service(self.db) as port:
            _,rid,code,reg,_=self.register(port,(a,bad,c),question(3))
            self.assertEqual(code,201,reg)
            task="/api/tasks/"+reg["batch_id"]
            self.assertEqual(self.upload(port,task,rid,0,a)[0],200)
            before=self.counts()
            self.assertEqual(self.upload(port,task,rid,1,bad)[0],400)
            self.assertEqual(self.counts(),before)
            status=self.call(port,task)[1]
            self.assertEqual((status["state"],status["ready"],status["result"]),("collecting",1,None))
            self.assertEqual(self.call(port,task+"/result.md")[0],409)
            self.assertNotEqual(self.call(port,task+"/sources/1/relation-compare",pick(1,2))[0],200)

    def test_two_format_Word_pairs_full_worker_and_format_guard(self):
        a,b,_,c=self.items
        self.assertTrue(row_comparison_batch((a[0],b[0])))
        self.assertTrue(row_comparison_batch((b[0],c[0])))
        self.assertFalse(row_comparison_batch((b[0],b[0])))
        with running_service(self.db) as port:
            for pair in ((a,b),(b,c)):
                task,done=self.start(port,pair)
                self.assertEqual(done["state"],"complete",done)
                self.assertIn("正文第 2 张表",done["result"]["text"])
                index=1 if pair[1] is b else 0
                code,proof=self.call(port,task+f"/sources/{index}/relation-compare",pick(2,3))
                self.assertEqual(code,200,proof)
                self.assertEqual((proof["value"],proof["cell_type"]),("008","text"))
                self.assertEqual(self.call(port,task+"/result.md")[0],200)


    def test_Word_compare_canonical_withheld_downgrade_never_grants_old_mobile_TXT_source(self):
        a,b,_,_=self.items
        with running_httpd(self.db) as app:
            port=app.server_port
            task,done=self.start(port,(a,b))
            self.assertEqual(done["state"],"complete")
            key=task.split("/")[-1]
            wb=app.workbench
            with self.assertRaises(Problem) as healthy:
                wb.preview_source(key,0)
            self.assertEqual(healthy.exception.status,403)
            withheld=withhold_attachment_draft(done["result"]["files"])
            with closing(sqlite3.connect(self.db)) as db:
                prior,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
            # Only the stored result changes, not the exact question, its
            # registration/outbox, manifest, scope or the actual originals.
            with closing(sqlite3.connect(self.db)) as db,db:
                db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",
                           (json.dumps(withheld,ensure_ascii=False),key))
            try:
                self.assertEqual(self.call(port,task)[1]["result"],withheld)
                status,markdown=self.call(port,task+"/result.md")
                self.assertEqual(status,200)
                self.assertIn(withheld["text"].encode(),markdown)
                self.assertNotIn(ENTITY.encode(),markdown)
                self.assertEqual(self.call(port,task+"/sources/1/relation-compare",pick(2,3))[0],404)
                # The owner-facing original preview remains an explicitly
                # granted desktop action, not an old phone entitlement.
                self.assertEqual(self.call(port,task+"/sources/0",{})[0],200)
                with self.assertRaises(Problem) as blocked:
                    wb.preview_source(key,0)
                self.assertEqual(blocked.exception.status,403)
            finally:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(prior,key))
            self.assertEqual(self.call(port,task)[1]["result"],done["result"])

    def test_genuine_older_value_free_terminal_and_current_missing_proof_never_become_phone_Word_scope(self):
        def tsv(*rows,header=HEADER):
            return src("旧合成.txt", "\n".join("\t".join(r) for r in (header,*rows)).encode())

        label="Pebble-91"
        old_query=f"逐份比较这2份附件中「Field」为「{label}」的「Value」原文字面及原始类型"
        old_items=(tsv((label,"OLD-PRIVATE-LITERAL"),header=("Field","Value")),
                   word((("Field","Value"),(label,"OLD-PRIVATE-LITERAL"))))
        self.assertTrue(is_field_table(old_items[1][0],old_items[1][1]))
        def generic(port,query):
            _,rid,code,reg,_=self.register(port,old_items,query)
            self.assertEqual(code,201,reg)
            task="/api/tasks/"+reg["batch_id"]
            for i,original in enumerate(old_items):
                self.assertEqual(self.upload(port,task,rid,i,original)[0],200)
            state=self.finish(port,task)
            self.assertEqual(state["state"],"complete",state)
            public=withhold_attachment_draft(state["result"]["files"])
            self.assertEqual(state["result"],public)
            return task,public
        with running_httpd(self.db) as app:
            port=app.server_port
            # Replay the prior generic dispatcher on independent new stock
            # Field/Value sources, not manufacture a prior result record.
            with (patch("server._relation_plan",return_value=None),
                  patch("server._relation_requested",return_value=False),
                  patch("server._comparison_requested",return_value=False),
                  patch("server.RowComparisonPlan.parse",return_value=None)):
                old,public=generic(port,old_query)
                old_export=self.call(port,old+"/result.md")
            self.assertEqual(self.call(port,old)[1]["result"],public)
            self.assertEqual(self.call(port,old+"/result.md"),old_export)
            self.assertNotIn(b"OLD-PRIVATE-LITERAL",old_export[1])
            with self.assertRaises(Problem) as denied:
                app.workbench.preview_source(old.split("/")[-1],0)
            self.assertEqual(denied.exception.status,403)
            # Same originals, ordinary legacy generic question: old
            # independent raw TXT preview behavior is unaffected.
            generic_task,_=generic(port,"普通原件整理")
            self.assertIn("OLD-PRIVATE-LITERAL",app.workbench.preview_source(generic_task.split("/")[-1],0)["text"])
            # Current comparison with missing entity in the other original
            # reaches a true failed terminal, never a withheld downgrade.
            missing=tsv((OTHER,"8"))
            task,failed=self.start(port,(missing,self.items[1]))
            self.assertEqual((failed["state"],failed["result"]),("failed",None))
            self.assertEqual(self.call(port,task+"/result.md")[0],409)
            with self.assertRaises(Problem):
                app.workbench.preview_source(task.split("/")[-1],0)
