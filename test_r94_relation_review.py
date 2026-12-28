"""Independent R94 ordinary-only synthetic relation witness review."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from test_attachment_typed_field import book_xml, cols, src, txt
from test_task_alerts import running_httpd
from mobile_backend_local import bind_local_status_backend
from mobile_source_preview import LocalMobileSourcePreview

ENTITY_FIELD, TARGET_FIELD, ENTITY, OTHER, VALUE = "托盘代码","登记舱","Islet-T5","Delta-V2","Tern-803"
Q = f"逐份核对这2份附件中「{ENTITY_FIELD}」为「{ENTITY}」的「{TARGET_FIELD}」原文值"
T=txt('\n'.join("\t".join(x) for x in ((ENTITY_FIELD,TARGET_FIELD),(OTHER,VALUE),(ENTITY,VALUE))),name="甲.tsv.txt")
B=src("记录.xlsx",book_xml(cols(1,ENTITY_FIELD,TARGET_FIELD)+cols(11,ENTITY,VALUE)+cols(17,OTHER,VALUE))[1])
ROWS=(T,B)
M=lambda rows:[{"filename":n,"sha256":h} for n,_,h in rows]
S=lambda **over:dict({"format":"xlsx","region":"项目","row":11,"entity_field":ENTITY_FIELD,"entity":ENTITY,"target_field":TARGET_FIELD,"cell_type":"text"},**over)

class Review(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))/"only_synthetic.sqlite"
        self.model = self.enterContext(patch("server.ask_model",side_effect=AssertionError("provider must not run")))
        self.transport = self.enterContext(patch("attachment_model_transport.PreparedRequest.send",side_effect=AssertionError("no egress")))
    def call(self, port, path, body=None, *, origin=True):
        h={"Content-Type":"application/json"}
        if origin: h|={"Origin":f"http://127.0.0.1:{port}","Sec-Fetch-Site":"same-origin"}
        with closing(HTTPConnection("127.0.0.1",port,timeout=5)) as c:
            c.request("GET" if body is None else "POST",path,json.dumps(body).encode() if body is not None else None,h)
            r=c.getresponse();b=r.read()
            self.assertEqual(r.getheader("Cache-Control"),"no-store")
            return r.status,json.loads(b) if "json" in r.getheader("Content-Type","") else b
    def settle(self,port,p):
        until=monotonic()+5
        while monotonic()<until:
            status,row = self.call(port,p)
            self.assertEqual(status,200)
            if row["state"] in ("complete","failed"):return row
            sleep(.015)
        self.fail("new synthetic task did not settle")
    def batch(self,port, *, rows=ROWS,prompt=Q,manual=False):
        s,thread=self.call(port,"/api/assistant/threads",{"title":"Independent synthetic receipt"})
        self.assertEqual(s,200)
        rid=uuid4().hex
        if manual:
            s,row=self.call(port,"/api/tasks",{"instruction":prompt,"expected":len(rows)})
            if s!=201:return s,row
            k=row["batch_id"]
            self.assertEqual(self.call(port,f"/api/assistant/threads/{thread['id']}/task-links",{"task_id":k})[0],200)
        else:
            s,row=self.call(port,f"/api/assistant/threads/{thread['id']}/attachment-batches",{"request_id":rid,"instruction":prompt,"expected":len(rows),"files":M(rows)})
            if s!=201:return s,row
            k=row["batch_id"]
        p=f"/api/tasks/{k}"
        for i,(name,raw,digest) in enumerate(rows):
            s,_=self.call(port,p+"/files",{"filename":name,"event_id":f"{rid}:{i}","data":b64encode(raw).decode()})
            self.assertEqual(s,200)
        return p,self.settle(port,p)
    def saved(self,k):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT result FROM workbench_tasks WHERE id=?",(k,)).fetchone()[0]
    def set_saved(self,k,saved):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(saved,k))
    def no_value(self,port,p):
        q=self.call(port,p)[1]
        self.assertEqual((q["state"],q["result"]),("failed",None),q)
        self.assertEqual(self.call(port,p+"/result.md")[0],409)
        st,b=self.call(port,p+"/sources/1/relation",S())
        self.assertEqual(st,409);self.assertEqual(set(b),{"error"})
        self.assertNotIn(VALUE,b["error"])
        # Old raw/preview/download operations must not return selected
        # relation source bytes when the other registered original is stale.
        for path in ("/sources/0","/sources/1","/sources/1/download"):
            self.assertEqual(self.call(port,p+path,{})[0],409,path)
    def test_registered_fresh_vs_wrong_relation_from_same_value_and_old_batch_receipt(self):
        with running_httpd(self.path,model="synthetic-unused") as app:
            port=app.server_port
            p, row=self.batch(port); k=p.rsplit("/",1)[-1]
            self.assertEqual(row["state"],"complete",row)
            self.assertEqual(row["result"]["mode"],"literal-fields")
            self.assertIn(VALUE,row["result"]["text"])
            good,proof=self.call(port,p+"/sources/1/relation",S());self.assertEqual(good,200,proof)
            self.assertEqual((proof["kind"],proof["task_id"],proof["attachment"],proof["filename"],
                              proof["sha256"],proof["value"],proof["cell_type"]),
                             ("row-witness",k,2,B[0],B[2],VALUE,"text"))
            self.assertEqual(proof["context_refs"],[
                {"format":"xlsx","region":"项目","row":1,"column":1},
                {"format":"xlsx","region":"项目","row":1,"column":2},
                {"format":"xlsx","region":"项目","row":11,"column":1}])
            self.assertEqual(proof["value_anchor"],{"format":"xlsx","region":"项目","row":11,"column":2})
            good,_=self.call(port,p+"/sources/0/relation",S(format="txt",region=None,row=3));self.assertEqual(good,200)
            md=self.call(port,p+"/result.md")
            self.assertEqual(md[0],200);self.assertNotIn(b"typed_inline_relation",md[1])
            for selection in (S(row=17),S(entity=OTHER),S(entity=OTHER,row=17),S(row=True),S(region="其他表"),S(cell_type="number")):
                code,err=self.call(port,p+"/sources/1/relation",selection);self.assertIn(code,(400,409))
                self.assertNotIn(VALUE,json.dumps(err))
            self.assertEqual(self.call(port,p+"/sources/1/relation",S(),origin=False)[0],403)
            self.assertEqual(self.call(port,p+"/sources/1/relation")[0],404)
            for old in ("/sources/1/cell","/sources/1/cells","/sources/1/row"):
                self.assertIn(self.call(port,p+old,S())[0],(400,404))
            backend=bind_local_status_backend(workspace_scope="fresh",assistant=app.assistant.store,workbench=app.workbench)
            self.assertIsNone(backend.task("fresh",k)) # actual XLSX local mobile exclusion
            t,other=self.batch(port); k2=t.rsplit("/",1)[-1]
            first_saved,second_saved=self.saved(k),self.saved(k2)
            self.assertNotEqual(first_saved,second_saved)
            self.set_saved(k2,first_saved)
            self.no_value(port,t)
            self.set_saved(k2,second_saved)
            self.assertEqual(self.call(port,t)[1]["result"],other["result"])
            # No permanent changes to the original source through a rolled
            # back transaction; never claim recovery from a new/broken pin.
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",(T[1].replace(b"Delta",b"Lotus"),k,T[0]))
                db.rollback()
            self.assertEqual(self.call(port,p+"/result.md"),md)
            with closing(sqlite3.connect(self.path)) as db,db:
                db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",(T[1].replace(b"Delta",b"Lotus"),k,T[0]))
            self.no_value(port,p)
        with running_httpd(self.path,model="synthetic-unused") as app:
            self.no_value(app.server_port,p)
        self.model.assert_not_called()
        self.transport.assert_not_called()
    def test_nonregistered_manual_and_text_only_never_gain_relation_or_model(self):
        with running_httpd(self.path,model="synthetic-unused") as app:
            port=app.server_port
            with closing(sqlite3.connect(self.path)) as db:
                before=db.execute("SELECT count(*) FROM batches").fetchone()
            for rows,manual in ((ROWS,True),((T,txt(T[1].decode().replace(OTHER,"Fawn-P1"),name="乙.txt")),False)):
                status,err=self.batch(port,rows=rows,manual=manual)
                self.assertEqual(status,400,err)
            code,row=self.call(port,"/api/tasks",{"instruction":Q,"expected":0})
            self.assertEqual(code,400,row)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM batches").fetchone(),before)
        self.model.assert_not_called()
        self.transport.assert_not_called()

    def test_new_relation_receipt_cannot_be_misclassified_as_old_offline_excerpt(self):
        with running_httpd(self.path,model="synthetic-unused") as app:
            port=app.server_port
            p,row=self.batch(port);k=p.rsplit("/",1)[-1]
            self.assertEqual(row["state"],"complete",row)
            saved=json.loads(self.saved(k))
            # A synthetic corrupted old-format result with no relation receipt
            # but the same manifest and body. Legacy genuine offline excerpt
            # is impossible for an XLSX relation under the previous route.
            saved.pop("typed_inline_relation")
            saved["mode"]="offline"
            saved["text"]=saved["text"].split("\n",1)[1]
            self.set_saved(k,json.dumps(saved))
            self.no_value(port,p)
            saved["mode"]="attachment-withheld"
            self.set_saved(k,json.dumps(saved))
            self.no_value(port,p)
        self.model.assert_not_called()
        self.transport.assert_not_called()

    def test_connector_task_and_granted_mobile_status_do_not_acquire_relation_route(self):
        from feishu_intake import FeishuIntake
        from test_feishu_bridge import ROUTE, message
        from mobile_sessions import MobileSessionStore
        from mobile_grants import MobileGrantStore
        from literal_fields import requested
        self.assertIsNone(requested(Q))
        with FeishuIntake(self.path,ROUTE,lambda resource,limit:T[1]) as intake, running_httpd(
                self.path,model="synthetic-unused") as app:
            port=app.server_port
            p,row=self.batch(port)
            self.assertEqual(row["state"],"complete")
            k=p.rsplit("/",1)[-1]
            s=MobileSessionStore(self.path.with_name("synthetic-phone.sqlite"),"fresh")
            g=MobileGrantStore(s)
            lane=LocalMobileSourcePreview(g,assistant=app.assistant.store,workbench=app.workbench)
            claim=s.claim_invite(s.new_invite())
            pending=s.pending_pair()
            self.assertTrue(s.approve_pair(pending.pair_id,pending.comparison_code))
            device=s.redeem_claim(claim.claim_secret)
            self.assertTrue(g.replace(device.device_id,task_ids=frozenset({k})))
            with patch.object(app.workbench,"preview_source",side_effect=AssertionError("denied before original read")) as source:
                self.assertFalse(lane.approve(device.device_id,k,0,sha256(T[1]).hexdigest(),confirmed=True))
                self.assertIsNone(lane.preview(device.session_secret,k,0,trusted_origin=True))
                source.assert_not_called()
            a=message(0,count=2)
            a["event"]["message"]["content"]=json.dumps({"text":"/collect 2 "+Q})
            connector=intake.submit_authenticated(a)["batch_id"]
            for n in (1,2):intake.submit_authenticated(message(n,anchor=0))
            self.assertEqual(app.workbench.register_feishu_jobs(intake),[connector])
            connector_path="/api/tasks/"+connector
            result=self.settle(port,connector_path)
            self.assertEqual(result["source"],"feishu")
            self.assertEqual((result["state"],result["result"]),("failed",None))
            self.assertEqual(self.call(port,connector_path+"/sources/0/relation",S(format="txt",region=None,row=3))[0],409)
        self.model.assert_not_called()
        self.transport.assert_not_called()
