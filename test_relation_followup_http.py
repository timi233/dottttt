"""Explicit transient same-batch another-entity comparison; no task or model writes."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from test_attachment_typed_field import src,book_xml,cols,typed_row
import test_chat_attachment_batches as fixture
from test_task_alerts import running_service
from test_word_table_offline_field import DOCX_AVAILABLE,stock_table
from openqa_publication import withhold_attachment_draft

HEADER=("工位标签","放置区")
OLD,NEW,ONLY_ONE="Ivy-17","Cedar-89","Birch-99"


def question(n,entity,*,header=HEADER,compare=True):
    if compare:
        return f"逐份比较这{n}份附件中「{header[0]}」为「{entity}」的「{header[1]}」原文字面及原始类型"
    return f"逐份核对这{n}份附件中「{header[0]}」为「{entity}」的「{header[1]}」原文值"


def material(*,with_word=False):
    text=src("合成原件.txt",b"\xef\xbb\xbf"+
             f"{HEADER[0]}\t{HEADER[1]}\r\n{OLD}\tOld-Lane\r\n{NEW}\t006\r\n{ONLY_ONE}\tDO-NOT-RELEASE".encode())
    _,raw,_=book_xml(cols(1,*HEADER)+cols(7,OLD,"Old-Lane")+typed_row(11,NEW,"n","6"))
    excel=src("同名合成.xlsx",raw)
    if not with_word:
        return text,excel
    word=src("同名合成.docx",stock_table((HEADER,(OLD,"Old-Lane")),
            (HEADER,("Other-11","OTHER"),(NEW,"006"))))
    return text,word,excel


def manifest(items):
    return [{"filename":n,"sha256":h} for n,_,h in items]


def scope(query,items):
    return sha256(json.dumps(["row-witness-compare-v1",sha256(query.encode()).hexdigest(),
                   tuple((n,d) for n,_,d in items)],ensure_ascii=True,separators=(",",":")).encode("ascii")).hexdigest()


class RelationFollowupHTTP(TestCase):
    call=fixture.ChatAttachmentBatchTests.call
    thread=fixture.ChatAttachmentBatchTests.thread
    links=fixture.ChatAttachmentBatchTests.links

    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory()))/"same-batch.sqlite"
        self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no provider")))

    def start(self,port,items,*,query=None):
        thread=self.thread(port); rid=uuid4().hex
        query=question(len(items),OLD) if query is None else query
        code,receipt=self.call(port,f"/api/assistant/threads/{thread}/attachment-batches",
            {"request_id":rid,"instruction":query,"expected":len(items),"files":manifest(items)})
        self.assertEqual(code,201,receipt)
        key=receipt["batch_id"];task="/api/tasks/"+key
        for i,(n,b,_) in enumerate(items):
            code,status=self.call(port,task+"/files",{"event_id":f"{rid}:{i}","filename":n,"data":b64encode(b).decode()})
            self.assertEqual(code,200,status)
        until=monotonic()+5
        while monotonic()<until:
            code,status=self.call(port,task)
            self.assertEqual(code,200)
            if status["state"] in ("complete","failed"):
                self.assertEqual(status["state"],"complete",status)
                return thread,key,status["result"]
            sleep(.02)
        self.fail("real original comparison worker did not settle")

    def request(self,port,items,*,new=NEW):
        return {"epoch":self.call(port,"/api/assistant")[1]["memory_create_epoch"],
                "source_scope_sha256":scope(question(len(items),OLD),items),
                "instruction":question(len(items),new),"files":manifest(items)}

    def route(self,thread,key):
        return f"/api/assistant/threads/{thread}/tasks/{key}/relation-followup"

    @staticmethod
    def snapshot(db):
        tables=("batches","files","outbox","workbench_tasks","workbench_chat_batch_requests",
                "workbench_chat_task_links","assistant_threads","assistant_messages","assistant_task_alerts",
                "native_attachment_reservations","workbench_mobile_literal_results")
        return tuple(tuple(db.execute("SELECT * FROM "+t).fetchall()) for t in tables)

    def expected_sources(self,items):
        positions=[("txt",None,3,"006","text")]
        if len(items)==3:
            positions.append(("docx",2,3,"006","text"))
        positions.append(("xlsx","项目",11,"6","number"))
        records=[]
        for slot,((n,_,h),(fmt,reg,row,value,kind)) in enumerate(zip(items,positions,strict=True),1):
            ref=lambda r,c: {"format":fmt,"region":reg,"row":r,"column":c}
            records.append({"attachment":slot,"filename":n,"sha256":h,"entity_field":HEADER[0],
                "entity":NEW,"target_field":HEADER[1],"value":value,"cell_type":kind,
                "context_refs":[ref(1,1),ref(1,2),ref(row,1)],"value_anchor":ref(row,2)})
        return records

    def assert_transient(self,port,thread,key,items,request):
        code,response=self.call(port,self.route(thread,key),request)
        self.assertEqual(code,200,response)
        self.assertEqual(set(response),{"kind","epoch","thread_id","task_id","source_scope_sha256",
                           "instruction","scope_sha256","result","sources"})
        self.assertEqual({k:response[k] for k in ("epoch","source_scope_sha256","instruction")},
                         {k:request[k] for k in ("epoch","source_scope_sha256","instruction")})
        self.assertEqual((response["kind"],response["thread_id"],response["task_id"]),
                         ("relation-followup",thread,key))
        self.assertEqual(response["scope_sha256"],scope(request["instruction"],items))
        self.assertNotEqual(response["scope_sha256"],request["source_scope_sha256"])
        result=response["result"]
        self.assertEqual(result.keys(),{"mode","files","text"})
        self.assertEqual(result["files"],manifest(items))
        self.assertEqual(result["mode"],"literal-fields")
        for part in (NEW,'TXT 第 3 行','"006"〔原文类型：文本〕','实体 A11 / 值 B11："6"〔原文类型：数值（未格式化）〕',
                     "字面值：不一致；原始类型：不一致。","未调用模型"):
            self.assertIn(part,result["text"])
        for forbidden in (OLD,"Old-Lane","DO-NOT-RELEASE",ONLY_ONE):
            self.assertNotIn(forbidden,result["text"])
        self.assertEqual(response["sources"],self.expected_sources(items))
        return response

    @skipUnless(DOCX_AVAILABLE,"pinned actual Word writer unavailable")
    def test_actual_three_format_other_entity_ephemeral_no_writes_or_old_source_authority(self):
        items=material(with_word=True)
        with running_service(self.db) as port:
            thread,key,prior=self.start(port,items)
            task="/api/tasks/"+key
            old=question(len(items),OLD)
            md=self.call(port,task+"/result.md")
            before=self.call(port,task)
            req=self.request(port,items)
            self.assertEqual(before[1]["instruction"],old)
            with closing(sqlite3.connect(self.db)) as db:
                state=self.snapshot(db)
                version=db.execute("PRAGMA data_version").fetchone()[0]
                # The existing ordinary receipt reader is used once for all
                # originals of each explicit transient query. No upload or
                # task worker is entered, even with new per-slot values.
                from attachment_model_owner import _registered_originals
                with patch("attachment_model_owner._registered_originals",wraps=_registered_originals) as read:
                    reply=self.assert_transient(port,thread,key,items,req)
                    self.assertEqual(read.call_count,1)
                self.assertEqual(self.snapshot(db),state)
                self.assertEqual(db.execute("PRAGMA data_version").fetchone()[0],version)
            self.assertEqual(self.call(port,task),before)
            self.assertEqual(self.call(port,task+"/result.md"),md)
            self.assertEqual(self.links(port,thread),[{"task_id":key,"state":"complete","inline":True}])
            # Followup provenance belongs only to its response. Never
            # rebind the existing source route to the new physical row.
            b=reply["sources"][1]
            pick={"format":"docx","region":2,"row":3,"entity_field":HEADER[0],
                  "entity":NEW,"target_field":HEADER[1],"cell_type":b["cell_type"]}
            self.assertEqual(self.call(port,task+"/sources/1/relation-compare",pick)[0],409)
            pick.update(region=1,row=2,entity=OLD)
            self.assertEqual(self.call(port,task+"/sources/1/relation-compare",pick)[0],200)
            self.assertEqual(self.call(port,task)[1]["result"],prior)

    def test_stale_scope_wrong_thread_plan_or_epoch_fail_before_BLOB_read(self):
        items=material()
        with running_service(self.db) as port:
            thread,key,_=self.start(port,items)
            path=self.route(thread,key); other=self.thread(port)
            req=self.request(port,items)
            with patch("attachment_model_owner._registered_originals",side_effect=AssertionError("early rejection must not read")):
                for bad in ({**req,"epoch":"0"*32},{**req,"source_scope_sha256":"0"*64},
                            {**req,"instruction":question(2,OLD)},{**req,"instruction":question(2,NEW,compare=False)},
                            {**req,"instruction":question(2,NEW,header=(HEADER[0],"另一字段"))},
                            {**req,"instruction":question(3,NEW)}, {**req,"instruction":"另一个工位呢？"},
                            {**req,"files":list(reversed(req["files"]))},
                            {**req,"files":[req["files"][0]]*2},{**req,"files":[]},
                            {**req,"files":[req["files"][0]]*9},{**req,"extra":"x"}):
                    code,response=self.call(port,path,bad)
                    self.assertIn(code,(400,409))
                    self.assertEqual(response.keys(),{"error"})
                    self.assertNotIn("006",response["error"])
                self.assertEqual(self.call(port,self.route(other,key),req)[0],409)
                self.assertEqual(self.call(port,path,req,origin=False)[0],403)
                self.assertEqual(self.call(port,path)[0],404)
                raw=json.dumps(req,ensure_ascii=False).encode()
                # Duplicate JSON key is invalid, rather than choosing the
                # final apparent question.
                duplicate=raw[:-1]+b',"epoch":"'+req["epoch"].encode()+b'"}'
                self.assertEqual(self.call(port,path,duplicate)[0],400)
            old_epoch=req["epoch"]
        with running_service(self.db) as port:
            path=self.route(thread,key)
            with patch("attachment_model_owner._registered_originals",side_effect=AssertionError("stale service must not read")):
                self.assertEqual(self.call(port,path,req)[0],409)
            current=self.request(port,items)
            self.assertNotEqual(current["epoch"],old_epoch)
            self.assertEqual(current["source_scope_sha256"],req["source_scope_sha256"])
            self.assert_transient(port,thread,key,items,current)

    def test_missing_other_entity_or_damaged_current_original_or_old_receipt_no_partial(self):
        items=material()
        with running_service(self.db) as port:
            thread,key,prior=self.start(port,items)
            path=self.route(thread,key);task="/api/tasks/"+key
            req=self.request(port,items)
            with closing(sqlite3.connect(self.db)) as db:
                before=self.snapshot(db)
                missing=self.call(port,path,{**req,"instruction":question(2,ONLY_ONE)})
                self.assertEqual(missing[0],409)
                self.assertEqual(missing[1].keys(),{"error"})
                self.assertNotIn("DO-NOT-RELEASE",missing[1]["error"])
                self.assertEqual(self.snapshot(db),before)
                saved,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
                seq,old_raw=db.execute("SELECT seq,content FROM files WHERE batch_id=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
                digest,=db.execute("SELECT instruction_sha256 FROM workbench_chat_batch_requests WHERE batch_id=?",(key,)).fetchone()
            mutations=[
                (("UPDATE files SET content=? WHERE seq=?",(old_raw+b"!",seq)),
                 ("UPDATE files SET content=? WHERE seq=?",(old_raw,seq))),
                (("UPDATE workbench_tasks SET result=? WHERE id=?",
                  (json.dumps(withhold_attachment_draft(prior["files"]),ensure_ascii=False),key)),
                 ("UPDATE workbench_tasks SET result=? WHERE id=?",(saved,key))),
                (("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",("0"*64,key)),
                 ("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",(digest,key))),
            ]
            changed=json.loads(saved);changed["typed_inline_relation_compare"]="0"*64
            mutations.append((("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(changed,ensure_ascii=False),key)),
                              ("UPDATE workbench_tasks SET result=? WHERE id=?",(saved,key))))
            for mutate,restore in mutations:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute(*mutate)
                try:
                    code,error=self.call(port,path,req)
                    self.assertEqual(code,409)
                    self.assertEqual(error.keys(),{"error"})
                    self.assertNotIn("006",error["error"])
                finally:
                    with closing(sqlite3.connect(self.db)) as db,db:
                        db.execute(*restore)
                self.assertEqual(self.call(port,task)[1]["result"],prior)
                self.assert_transient(port,thread,key,items,req)

    def test_successful_old_equality_is_not_a_comparison_followup_grant(self):
        items=material()
        with running_service(self.db) as port:
            thread,key,prior=self.start(port,items,query=question(2,OLD,compare=False))
            self.assertIn("已核对原文关系",prior["text"])
            req=self.request(port,items)
            with patch("attachment_model_owner._registered_originals",side_effect=AssertionError("old equality cannot grant followup")):
                self.assertEqual(self.call(port,self.route(thread,key),req)[0],409)
            self.assertEqual(self.call(port,"/api/tasks/"+key)[1]["result"],prior)
