"""Ordinary Chat relation admission, real loopback worker and sealed source reads."""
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

from server import Problem, Workbench
from test_attachment_typed_field import book_xml, cols, src, typed_row
import test_chat_attachment_batches as chat_fixture
from test_task_alerts import running_httpd, running_service

HEAD = ("设备号", "分拣区")
ENTITY, OTHER, VALUE = "Aster-72", "Fern-26", "Amber-N8"
PROMPT = f"逐份核对这3份附件中「{HEAD[0]}」为「{ENTITY}」的「{HEAD[1]}」原文值"


def workbook(*rows, secondary=None):
    _, raw, _ = book_xml(cols(1, *HEAD) + "".join(rows), secondary=secondary)
    return src("同名清单.xlsx", raw)


def text(*rows, name="路径登记.txt", header=HEAD):
    data = "\r\n".join("\t".join(row) for row in (header, *rows))
    return src(name, b"\xef\xbb\xbf" + data.encode())


def request_row(row=7, *, fmt="xlsx", region="项目", **changes):
    return {"format":fmt, "region":region, "row":row,
            "entity_field":HEAD[0], "entity":ENTITY,
            "target_field":HEAD[1], "cell_type":"text", **changes}


class RelationHTTP(TestCase):
    call = chat_fixture.ChatAttachmentBatchTests.call
    thread = chat_fixture.ChatAttachmentBatchTests.thread
    links = chat_fixture.ChatAttachmentBatchTests.links

    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "relation.sqlite"
        self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        self.enterContext(patch("attachment_model_transport.PreparedRequest.send",
                                side_effect=AssertionError("no provider")))
        self.data = (text((ENTITY,VALUE),(OTHER,VALUE)),
                     workbook(cols(7,ENTITY,VALUE),cols(9,OTHER,VALUE)),
                     workbook(cols(5,OTHER,VALUE),cols(11,ENTITY,VALUE)))

    def counts(self):
        names = ("batches","workbench_tasks","workbench_chat_task_links","workbench_chat_batch_requests",
                 "files","outbox","assistant_task_alerts","native_attachment_reservations",
                 "workbench_mobile_literal_results")
        with closing(sqlite3.connect(self.db)) as db:
            return tuple(db.execute("SELECT count(*) FROM "+n).fetchone()[0] for n in names)

    def payload(self, items=None, question=PROMPT):
        items = self.data if items is None else items
        return {"request_id":uuid4().hex,"instruction":question,"expected":len(items),
                "files":[{"filename":n,"sha256":d} for n,_,d in items]}

    def upload(self, port, task, rid, i, source):
        name, raw, _ = source
        return self.call(port,task+"/files",{"event_id":f"{rid}:{i}","filename":name,
            "data":b64encode(raw).decode()})

    def finish(self,port,task):
        limit = monotonic()+5
        while monotonic()<limit:
            code,current = self.call(port,task)
            self.assertEqual(code,200,current)
            if current["state"] in ("complete","failed"):
                return current
            sleep(.02)
        self.fail("real worker did not reach terminal state")

    def start(self,port,items=None,question=PROMPT):
        items = self.data if items is None else items
        thread = self.thread(port)
        body = self.payload(items,question)
        collection = f"/api/assistant/threads/{thread}/attachment-batches"
        code,receipt = self.call(port,collection,body)
        self.assertEqual(code,201,receipt)
        self.assertEqual(self.call(port,collection,body),(200,receipt))
        task = "/api/tasks/"+receipt["batch_id"]
        for i,source in enumerate(items):
            code,received = self.upload(port,task,body["request_id"],i,source)
            self.assertEqual(code,200,received)
            if i<len(items)-1:
                self.assertEqual((received["state"],received["result"]),("collecting",None))
        return task,thread,self.finish(port,task)

    def proof(self,port,task,index,row,fmt="xlsx",region="项目"):
        response = self.call(port,task+f"/sources/{index}/relation",
                             request_row(row,fmt=fmt,region=region))
        self.assertEqual(response[0],200,response[1])
        proof = response[1]
        n,_,d = self.data[index]
        expect_ref = lambda r,c: {"format":fmt,"region":region,"row":r,"column":c}
        scope = sha256(json.dumps(["row-witness-v2",sha256(PROMPT.encode()).hexdigest(),
                            tuple((n,h) for n,_,h in self.data)],ensure_ascii=True,
                           separators=(",",":")).encode("ascii")).hexdigest()
        self.assertEqual(proof,{"kind":"row-witness","attachment":index+1,
            "task_id":task.rsplit("/",1)[-1],"filename":n,"sha256":d,"scope_sha256":scope,
            "entity_field":HEAD[0],"entity":ENTITY,"target_field":HEAD[1],
            "value":VALUE,"cell_type":"text",
            "context_refs":[expect_ref(1,1),expect_ref(1,2),expect_ref(row,1)],
            "value_anchor":expect_ref(row,2)})
        return response

    def test_real_worker_receipt_sources_export_restart_and_same_name_slots(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            task,thread,current = self.start(port)
            self.assertEqual(current["state"],"complete",current)
            result=current["result"]
            self.assertEqual(result.keys(),{"mode","files","text"})
            self.assertEqual(result["mode"],"literal-fields")
            for piece in ("已核对原文关系 · 3 份附件",ENTITY,VALUE,"原文类型：文本",
                          "TXT 第 2 行","实体 A7 / 值 B7","实体 A11 / 值 B11","未调用模型"):
                self.assertIn(piece,result["text"])
            for piece in (OTHER,"B9","B5","typed_inline_relation"):
                self.assertNotIn(piece,result["text"])
            self.assertEqual(self.links(port,thread),[{"task_id":task.split("/")[-1],"state":"complete","inline":True}])
            self.assertEqual(self.links(port,self.thread(port)),[])
            code,markdown=self.call(port,task+"/result.md")
            self.assertEqual(code,200)
            self.assertIn(result["text"].encode(),markdown)
            self.assertNotIn(b"typed_inline_relation",markdown)
            expected = [self.proof(port,task,0,2,"txt",None),self.proof(port,task,1,7),self.proof(port,task,2,11)]
            self.assertEqual(self.call(port,task+"/sources/0",{})[0],200)
            self.assertEqual(self.call(port,task+"/sources/1",{})[0],200)
            self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],200)
            with self.assertRaises(Problem) as mobile:
                app.workbench.preview_source(task.split("/")[-1],0)
            self.assertEqual(mobile.exception.status,403)
            path=task+"/sources/1/relation"
            for body in (request_row(9),request_row(11),request_row(True),request_row(entity=OTHER),
                         request_row(target_field="其它"),request_row(cell_type="number"),
                         request_row(region="旧表"),request_row(fmt="txt",region=None),
                         {**request_row(),"extra":"x"}):
                code,error=self.call(port,path,body)
                self.assertIn(code,(400,404,409))
                self.assertNotIn(VALUE,error["error"])
            self.assertEqual(self.call(port,path,request_row(),origin=False)[0],403)
            self.assertEqual(self.call(port,path)[0],404)
            for suffix,body in (("cell",{"cell":"B7","sheet":"项目"}),
                                ("cells",{}),("row",{"field":HEAD[1],"table":1,"row":7})):
                self.assertNotEqual(self.call(port,task+"/sources/1/"+suffix,body)[0],200)
            before=self.counts()
        with running_service(self.db) as port:
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.assertEqual(self.call(port,task+"/result.md"),(200,markdown))
            self.assertEqual([self.proof(port,task,0,2,"txt",None),self.proof(port,task,1,7),
                              self.proof(port,task,2,11)],expected)
            self.assertEqual(self.counts(),before)
            self.assertEqual(before[-2:],(0,0))

    def test_invalid_registration_manual_and_worker_no_partial_values(self):
        with running_service(self.db,model="fixture-never-called") as port:
            owner=self.thread(port)
            collection=f"/api/assistant/threads/{owner}/attachment-batches"
            before=self.counts()
            for body in (
                    self.payload(self.data[:2]), # wrong count
                    self.payload((self.data[0],self.data[1],self.data[1])),
                    self.payload((self.data[0],text((ENTITY,VALUE),name="x.txt"),
                                  text((ENTITY,VALUE),(OTHER,"different"),name="y.txt"))),
                    self.payload((self.data[0],self.data[1],src("not-allowed.docx",b"x"))),
                    self.payload(question=PROMPT.replace("这3份","这9份"))):
                self.assertEqual(self.call(port,collection,body)[0],400)
            for expected in (0,3):
                self.assertEqual(self.call(port,"/api/tasks",{"instruction":PROMPT,"expected":expected})[0],400)
            self.assertEqual(self.counts(),before)
            a,_,c=self.data
            for bad in (workbook(cols(7,OTHER,VALUE)),workbook(cols(7,ENTITY,VALUE),cols(9,ENTITY,VALUE)),
                        workbook(cols(7,ENTITY,"OTHER")),workbook(cols(7,ENTITY)),
                        workbook(typed_row(7,ENTITY,"n","1")),workbook(cols(7,ENTITY,VALUE),cols(9,OTHER))):
                task,_,current=self.start(port,(a,bad,c))
                self.assertEqual((current["state"],current["result"]),("failed",None))
                self.assertIn("未给出部分值",current["error"])
                self.assertNotIn(VALUE,current["error"])
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
                self.assertEqual(self.call(port,task+"/sources/1/relation",request_row())[0],409)

    def test_registration_atomicity_and_cross_thread_replay(self):
        def prepare(app):
            app.workbench.db.execute("""CREATE TEMP TRIGGER fail_relation_registration
                BEFORE INSERT ON workbench_chat_batch_requests BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        with running_httpd(self.db,_prepare=prepare) as app:
            port=app.server_port
            owner,other=self.thread(port),self.thread(port)
            body=self.payload()
            collection=f"/api/assistant/threads/{owner}/attachment-batches"
            before=self.counts()
            self.assertEqual(self.call(port,collection,body)[0],500)
            self.assertEqual(self.counts(),before)
            self.assertFalse(app.workbench.db.in_transaction)
            with app.workbench.lock:
                app.workbench.db.execute("DROP TRIGGER fail_relation_registration")
            code,receipt=self.call(port,collection,body)
            self.assertEqual(code,201,receipt)
            self.assertEqual(self.call(port,f"/api/assistant/threads/{other}/attachment-batches",body)[0],409)
            self.assertEqual(self.call(port,collection,body),(200,receipt))
            task="/api/tasks/"+receipt["batch_id"]
            self.assertNotEqual(self.upload(port,task,body["request_id"],1,self.data[1])[0],200)
            changed=src(self.data[0][0],b"wrong data")
            self.assertEqual(self.upload(port,task,body["request_id"],0,changed)[0],409)
            self.assertEqual(self.call(port,task)[1]["ready"],0)
            self.assertEqual(self.links(port,other),[])

    def test_whole_batch_restore_status_export_all_source_paths_fail_closed(self):
        with running_service(self.db) as port:
            task,_,status=self.start(port)
            result=status["result"]
            markdown=self.call(port,task+"/result.md")
            key=task.split("/")[-1]
            with closing(sqlite3.connect(self.db)) as db:
                saved, = db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
                seq,raw=db.execute("SELECT seq,content FROM files WHERE batch_id=? ORDER BY seq LIMIT 1",(key,)).fetchone()
            checks = []
            no_marker=json.loads(saved);no_marker.pop("typed_inline_relation")
            unknown=json.loads(saved);unknown["typed_inline_relation_v2"]=unknown.pop("typed_inline_relation")
            wrong=json.loads(saved);wrong["text"]=wrong["text"].replace(VALUE,"FORGED")
            relabeled={**no_marker,"mode":"offline","text":no_marker["text"].split("\n",1)[1]}
            pretend_withheld={**relabeled,"mode":"attachment-withheld"}
            checks.extend((("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(v,ensure_ascii=False),key),
                            "UPDATE workbench_tasks SET result=? WHERE id=?",(saved,key))
                           for v in (no_marker,unknown,wrong,relabeled,pretend_withheld)))
            checks.append(("UPDATE files SET content=? WHERE seq=?",(raw.replace(b"Aster",b"Other"),seq),
                           "UPDATE files SET content=? WHERE seq=?",(raw,seq)))
            for corrupt,params,restore,restore_params in checks:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute(corrupt,params)
                try:
                    state=self.call(port,task)[1]
                    self.assertEqual((state["state"],state["result"]),("failed",None))
                    self.assertEqual(self.call(port,task+"/result.md")[0],409)
                    self.assertEqual(self.call(port,task+"/sources/0",{})[0],409)
                    self.assertEqual(self.call(port,task+"/sources/1",{})[0],409)
                    self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],409)
                    self.assertEqual(self.call(port,task+"/sources/1/relation",request_row())[0],409)
                finally:
                    with closing(sqlite3.connect(self.db)) as db,db:
                        db.execute(restore,restore_params)
                self.assertEqual(self.call(port,task)[1]["result"],result)
                self.assertEqual(self.call(port,task+"/result.md"),markdown)
                self.proof(port,task,1,7)

    def test_changed_registered_question_and_disguised_relation_never_fall_back(self):
        with running_service(self.db) as port:
            task,_,status=self.start(port)
            self.assertEqual(status["state"],"complete")
            key=task.rsplit("/",1)[-1]
            export=self.call(port,task+"/result.md")
            with closing(sqlite3.connect(self.db)) as db,db:
                prior,=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(key,)).fetchone()
                disguised=json.loads(prior)
                disguised.pop("typed_inline_relation")
                disguised["mode"]="offline"
                disguised["text"]=disguised["text"].split("\n",1)[1]
                db.execute("UPDATE batches SET instruction=? WHERE id=?",("普通材料概览",key))
                db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(disguised,ensure_ascii=False),key))
            try:
                state=self.call(port,task)[1]
                self.assertEqual((state["state"],state["result"]),("failed",None))
                self.assertEqual(self.call(port,task+"/result.md")[0],409)
                self.assertEqual(self.call(port,task+"/sources/0",{})[0],409)
                self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],409)
                self.assertEqual(self.call(port,task+"/sources/1/relation",request_row())[0],409)
            finally:
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute("UPDATE batches SET instruction=? WHERE id=?",(PROMPT,key))
                    db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(prior,key))
            self.assertEqual(self.call(port,task)[1]["result"],status["result"])
            self.assertEqual(self.call(port,task+"/result.md"),export)
            self.proof(port,task,1,7)

    def test_old_generic_result_not_promoted_and_old_projection_refuses_new_marker(self):
        # Simulate exactly the previous dispatcher for fresh synthetic inputs.
        # This does not construct stored report bytes or read historical data.
        with running_service(self.db) as port:
            with patch("server.RowWitnessPlan.parse",return_value=None),patch("server._relation_requested",return_value=False):
                old,_,status=self.start(port)
                self.assertEqual(status["result"]["mode"],"attachment-withheld")
                old_result=status["result"]
                old_export=self.call(port,old+"/result.md")
            self.assertEqual(self.call(port,old)[1]["result"],old_result)
            self.assertEqual(self.call(port,old+"/result.md"),old_export)
            self.assertEqual(self.call(port,old+"/sources/1/relation",request_row())[0],404)
            new,_,status=self.start(port)
            self.assertEqual(status["state"],"complete")
            # Old status/export used the mixed-field guard directly. It
            # cannot unwrap the new private relation receipt into a result.
            with patch.object(Workbench,"_checked_saved_result",Workbench._checked_saved_mixed_field):
                self.assertEqual(self.call(port,new)[1]["state"],"failed")
                self.assertEqual(self.call(port,new+"/result.md")[0],409)
                self.assertEqual(self.call(port,old)[1]["result"],old_result)
