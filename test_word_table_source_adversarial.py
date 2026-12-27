"""Word table source preview: actual loopback HTTP and exact synthetic OOXML.

Only disposable registered inline tasks. Corrupt stored representations on
purpose and require fresh proof; neither a matching filename, file digest,
nor an unkeyed receipt hash is enough to publish a selected Word row.
"""
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from attachment_typed_sources import pack_sources, TypedSourceError
from mobile_grants import MobileGrantStore
from mobile_sessions import MobileSessionStore
from mobile_source_preview import LocalMobileSourcePreview
from server import _mixed_field_binding, Problem
from test_attachment_typed_field import txt, check
from test_task_alerts import running_httpd
from test_word_table_offline_field import DOCX_AVAILABLE, H, word, test_part

KEY, VAL = "归档柜编号", "Sealed-205"
OTHER = "OTHER-ROW-DO-NOT-DISCLOSE"
QUESTION = f"这两份附件的「{KEY}」是什么？"


@unittest.skipUnless(DOCX_AVAILABLE, "pinned python-docx 1.2.0 stock table fixture required")
class ExactWordTableAdversarial(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.temp/"synthetic.sqlite"
        self.enterContext(patch("server.ask_model",side_effect=AssertionError("no provider request")))
        self.enterContext(patch("attachment_model_owner.originals",
                                side_effect=AssertionError("no model context")))
        self.first = txt(f"{KEY}：{VAL}")
        self.second = word((H,("备用编号",VAL)),(H,("维护区",OTHER),(KEY,VAL)))

    def request(self, port, path, body=None, *, status=200, headers=None):
        header = {"Content-Type":"application/json","Origin":f"http://127.0.0.1:{port}",
                  "Sec-Fetch-Site":"same-origin"}
        header.update(headers or {})
        with closing(HTTPConnection("127.0.0.1",port,timeout=5)) as client:
            client.request("GET" if body is None else "POST",path,
                           None if body is None else json.dumps(body).encode(),header)
            response=client.getresponse()
            data=json.loads(response.read())
            self.assertEqual(response.status,status,data)
            return data,response.headers

    def seed(self, port, inputs=None, *, question=QUESTION, thread=None):
        sources=(self.first,self.second) if inputs is None else inputs
        if thread is None:
            thread=self.request(port,"/api/assistant/threads",{"title":"同名合成会话"})[0]["id"]
        request_id=uuid4().hex
        props={"instruction":question,"request_id":request_id,"expected":len(sources),
               "files":[{"filename":n,"sha256":d} for n,_,d in sources]}
        task=self.request(port,f"/api/assistant/threads/{thread}/attachment-batches",props,status=201)[0]["batch_id"]
        for i,(name,body,digest) in enumerate(sources):
            self.request(port,f"/api/tasks/{task}/files",{"event_id":f"{request_id}:{i}",
                "filename":name,"data":base64.b64encode(body).decode()})
        until=monotonic()+5
        while monotonic()<until:
            state=self.request(port,f"/api/tasks/{task}")[0]
            if state["state"] in ("complete","failed"):
                self.assertEqual(state["state"],"complete",state)
                return task,thread,state["result"]
            sleep(.02)
        self.fail("synthetic task failed to reach terminal state")

    def route(self, task, index=1, suffix=""):
        return f"/api/tasks/{task}/sources/{index}{suffix}"

    def preview(self,port,task,*,status=200):
        body,headers=self.request(port,self.route(task),{},status=status)
        if status!=200:
            self.assertEqual(set(body),{"error"})
            self.assertNotIn(VAL,json.dumps(body,ensure_ascii=False))
            self.assertNotIn(OTHER,json.dumps(body,ensure_ascii=False))
        return body

    def positive(self,port,task):
        body=self.preview(port,task)
        self.assertEqual(set(body),{"kind","text","field","value","word_table_locator"})
        self.assertEqual((body["kind"],body["field"],body["value"]),("word_table",KEY,VAL))
        self.assertEqual(body["word_table_locator"],{
            "task_id":task,"attachment":2,"filename":self.second[0],"sha256":self.second[2],
            "table":2,"row":3,"field_column":1,"value_column":2})
        self.assertNotIn(OTHER,body["text"])
        self.assertNotIn("备用编号",body["text"])
        self.assertNotIn("维护区",body["text"])
        self.assertEqual(body["text"].count(VAL),1)
        return body

    def saved(self, db, task):
        raw=db.execute("SELECT result FROM workbench_tasks WHERE id=?",(task,)).fetchone()[0]
        return json.loads(raw)

    def bind(self, db, task, result):
        scope, question, thread, rid=db.execute("""SELECT b.scope,b.instruction,r.assistant_thread_id,r.request_id
            FROM batches b JOIN workbench_chat_batch_requests r ON r.batch_id=b.id WHERE b.id=?""",
            (task,)).fetchone()
        public={k:result[k] for k in ("mode","files","text")}
        result["typed_inline_field"]=_mixed_field_binding(task,tuple(json.loads(scope)),thread,rid,
                question,KEY,public)
        db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",(json.dumps(result,ensure_ascii=False),task))

    def reseal(self, db, task, source):
        # All currently cross-correlated storage metadata are changed together
        # to the forged Word BLOB. These are unkeyed integrity receipts, not
        # grant credentials or an independently signed original. The strict
        # document parser must still refuse layout that conceals data.
        name,raw,digest=source
        result=self.saved(db,task)
        self.assertIn("typed_inline_field",result)
        seq=db.execute("SELECT seq FROM files WHERE batch_id=? ORDER BY seq LIMIT 1 OFFSET 1",
                       (task,)).fetchone()[0]
        self.assertEqual(db.execute("UPDATE files SET filename=?,content=?,digest=? WHERE seq=?",
                                    (name,raw,digest,seq)).rowcount,1)
        result["files"][1]={"filename":name,"sha256":digest}
        db.execute("UPDATE workbench_chat_batch_requests SET manifest=? WHERE batch_id=?",
                   (json.dumps(result["files"],ensure_ascii=False,separators=(",",":")),task))
        payload=json.loads(db.execute("SELECT payload FROM outbox WHERE batch_id=?",(task,)).fetchone()[0])
        payload["files"][1].update(result["files"][1])
        db.execute("UPDATE outbox SET payload=? WHERE batch_id=?",(json.dumps(payload,ensure_ascii=False),task))
        self.bind(db,task,result)

    def malicious(self):
        base=self.second
        # Relationship text changes are part of the serialized ZIP bytes.
        # No network, Word renderer or URI resolver is used.
        return (
            ("external_relationship",test_part(base,"_rels/.rels",b'Target="word/document.xml"',
                             b'Target="https://fixture.invalid/x" TargetMode="External"')),
            ("target_hidden",word((H,(KEY,VAL)),tweak=lambda d:setattr(
                d.tables[0].cell(1,1).paragraphs[0].runs[0].font,"hidden",True))),
            ("unrelated_hidden",word((H,(KEY,VAL),("维护区",OTHER)),tweak=lambda d:setattr(
                d.tables[0].cell(2,1).paragraphs[0].runs[0].font,"hidden",True))),
            ("merged",word((H,(KEY,VAL)),tweak=lambda d:d.tables[0].cell(1,0).merge(d.tables[0].cell(1,1)))),
            ("nested",word((H,(KEY,VAL)),tweak=lambda d:d.tables[0].cell(1,1).add_table(rows=1,cols=2))),
            ("extra_note",word((H,(KEY,VAL)),tweak=lambda d:d.add_paragraph(OTHER))),
            ("altered_column_width",test_part(base,"word/document.xml",b'w:w="4320"',b'w:w="1"')),
            ("field_code",test_part(base,"word/document.xml",b"<w:r>",b'<w:r><w:fldChar w:fldCharType="begin"/>')),
            ("hidden_marker_in_other_row",test_part(base,"word/document.xml",b"<w:r>",b"<w:r><w:rPr><w:vanish/></w:rPr>")),
        )

    def test_resealed_malicious_word_blob_never_supplies_selected_or_partial_text(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            task,_,result=self.seed(port)
            self.assertEqual(result["mode"],"literal-fields")
            original=self.positive(port,task)
            with closing(sqlite3.connect(self.db)) as db:
                for kind,malicious in self.malicious():
                    with self.subTest(kind=kind):
                        # Separate pure reader negative; the new HTTP source
                        # proof must decline even if all stored pins now agree.
                        outcome=check((self.first,malicious),KEY)
                        self.assertEqual(outcome.kind,"unsupported")
                        self.assertNotIn(VAL,outcome.owner_text)
                        with db:
                            self.reseal(db,task,malicious)
                        self.preview(port,task,status=409)
                        with db:
                            self.reseal(db,task,self.second)
                        self.assertEqual(self.positive(port,task),original)

    def test_forged_display_text_with_recomputed_binding_does_not_authorize_other_row(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            task,_,_=self.seed(port)
            original=self.positive(port,task)
            with closing(sqlite3.connect(self.db)) as db:
                source=self.saved(db,task)
                for forged_text in (source["text"].replace("第 2 张表，第 3 行","第 1 张表，第 2 行"),
                                    source["text"].replace(VAL,OTHER),source["text"]+"\n未经核对的补充"):
                    with self.subTest(forged=forged_text!=source["text"]):
                        self.assertNotEqual(forged_text,source["text"])
                        altered=dict(source,text=forged_text)
                        with db:
                            self.bind(db,task,altered)
                        self.preview(port,task,status=409)
                        with db:
                            self.bind(db,task,dict(source))
            self.assertEqual(self.positive(port,task),original)

    def test_nonselected_original_changes_and_recovered_registration_mismatch_refuse_preview(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            task,thread,_=self.seed(port)
            self.positive(port,task)
            other=self.request(port,"/api/assistant/threads",{"title":"同名合成会话"})[0]["id"]
            with closing(sqlite3.connect(self.db)) as db:
                for command,params,restore,old in (
                    ("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                     (self.first[1].replace(b"Sealed",b"Forged"),task,self.first[0]),
                     "UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                     (self.first[1],task,self.first[0])),
                    ("UPDATE workbench_chat_task_links SET assistant_thread_id=? WHERE task_id=?",
                     (other,task),"UPDATE workbench_chat_task_links SET assistant_thread_id=? WHERE task_id=?",(thread,task)),
                    ("UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",
                     ("0"*64,task),"UPDATE workbench_chat_batch_requests SET instruction_sha256=? WHERE batch_id=?",
                     (sha256(QUESTION.encode()).hexdigest(),task)),
                    ("UPDATE outbox SET payload='{}' WHERE batch_id=?",(task,),
                     "UPDATE outbox SET payload=? WHERE batch_id=?",(db.execute("SELECT payload FROM outbox WHERE batch_id=?",(task,)).fetchone()[0],task)),
                ):
                    with self.subTest(command=command):
                        with db:
                            self.assertEqual(db.execute(command,params).rowcount,1)
                        self.preview(port,task,status=409)
                        with db:
                            self.assertEqual(db.execute(restore,old).rowcount,1)
                        self.positive(port,task)

    def test_cold_recovery_does_not_reuse_word_proof_if_another_original_changed(self):
        with running_httpd(self.db) as app:
            task,_,_=self.seed(app.server_port)
            original=self.positive(app.server_port,task)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                    (self.first[1]+b"!",task,self.first[0])).rowcount,1)
            db.commit()
        with running_httpd(self.db) as recovered:
            port=recovered.server_port
            self.preview(port,task,status=409)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                        (self.first[1],task,self.first[0])).rowcount,1)
                db.commit()
            self.assertEqual(self.positive(port,task),original)

    def test_registered_but_incomplete_or_ambiguous_table_has_no_row_proof(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            for variant in (word((H,("另一个字段",VAL))),word((H,(KEY,""))),
                            word((H,(KEY,VAL),(KEY,VAL))),word((H,(KEY," "+VAL)))):
                with self.subTest(digest=variant[2][:8]):
                    task,_,result=self.seed(port,(self.first,variant))
                    self.assertEqual(result["mode"],"literal-fields")
                    self.assertNotIn(VAL,result["text"])
                    self.preview(port,task,status=409)

    def test_no_generic_word_table_expansion_mobile_source_or_different_action(self):
        with running_httpd(self.db) as app:
            port=app.server_port
            task,_,_=self.seed(port)
            data=self.positive(port,task)
            endpoint=self.route(task)
            self.request(port,endpoint,status=404)
            for body in ({"file":"ignored.docx"},{"table":1,"row":2},{"path":"/tmp/other.docx"}):
                rejected,_=self.request(port,endpoint,body,status=400)
                self.assertEqual(set(rejected),{"error"})
            for headers in ({"Origin":"https://fixture.invalid"},{"Origin":"null"},
                            {"Sec-Fetch-Site":"cross-site"},{"Host":"fixture.invalid"}):
                rejected,_=self.request(port,endpoint,{},headers=headers,status=403)
                self.assertEqual(set(rejected),{"error"})
            self.request(port,self.route(task,suffix="/download"),{},status=415)
            generic,_,result=self.seed(port,question="请分析表格中的所有数据和原因")
            self.assertEqual(result["mode"],"attachment-withheld")
            self.preview(port,generic,status=409)
            with self.assertRaises(Problem) as err:
                app.workbench.preview_source(task,1)
            self.assertEqual(err.exception.status,415)
            # A real independent paired-device/status grant cannot enlarge
            # the existing text-only mobile source consent.
            sessions=MobileSessionStore(self.temp/"phone.sqlite","synthetic",now=lambda:100)
            grants=MobileGrantStore(sessions)
            lane=LocalMobileSourcePreview(grants,assistant=app.assistant.store,workbench=app.workbench)
            claim=sessions.claim_invite(sessions.new_invite())
            pending=sessions.pending_pair()
            self.assertTrue(sessions.approve_pair(pending.pair_id,pending.comparison_code))
            device=sessions.redeem_claim(claim.claim_secret)
            self.assertTrue(grants.replace(device.device_id,task_ids=frozenset({task})))
            self.assertFalse(lane.approve(device.device_id,task,1,
                              sha256(data["text"].encode()).hexdigest(),confirmed=True))
            self.assertIsNone(lane.preview(device.session_secret,task,1,trusted_origin=True))
            # A corrupted old mobile consent row is not enough either:
            # the consumer must still take the live text-only source policy.
            with sessions._tx() as db:
                db.execute("INSERT INTO mobile_source_grant VALUES(?,?,?,?)",
                           (device.device_id,task,1,sha256(data["text"].encode()).hexdigest()))
            self.assertIsNone(lane.preview(device.session_secret,task,1,trusted_origin=True))
            # Separately authorized model path must still refuse table
            # origins rather than import the new offline preview parser.
            with self.assertRaises(TypedSourceError):
                pack_sources((self.first,self.second),
                             sealed_manifest=((self.first[0],self.first[2]),(self.second[0],self.second[2])))


if __name__ == "__main__":
    unittest.main()
