"""Fresh stock Word-table row reopening through ordinary same-origin HTTP."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from server import _mixed_field_binding
from test_attachment_typed_field import src, txt, word, book, cols
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
from test_task_alerts import running_service

FIELD = "Dispatch latch"
VALUE = "Lilac-137"
Q = 'What is "Dispatch latch" across all three attachments?'


@skipUnless(DOCX_AVAILABLE, "pinned actual python-docx writer unavailable")
class WordTableSourcePreview(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))/"fixture.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        self.name = "同名记录.docx"
        self.table = src(self.name, stock_table(
            (("Field","Value"),("Unrelated","Hidden-113")),
            (("字段","值"),("Spare latch",VALUE),(FIELD,VALUE))))
        self.originals = (txt(FIELD+": "+VALUE), self.table, book(cols(7,FIELD,VALUE)))

    def call(self, port, path, body=None, *, origin=True):
        h = {"Content-Type":"application/json"}
        if origin:
            h.update(Origin=f"http://127.0.0.1:{port}", **{"Sec-Fetch-Site":"same-origin"})
        with closing(HTTPConnection("127.0.0.1",port,timeout=5)) as c:
            c.request("GET" if body is None else "POST",path,
                      json.dumps(body).encode("utf-8") if body is not None else None,h)
            resp=c.getresponse()
            data=resp.read()
            self.assertEqual("no-store",resp.getheader("Cache-Control"))
            return resp.status,json.loads(data) if "json" in resp.getheader("Content-Type","") else data

    def start(self, port, rows=None, prompt=Q):
        rows = self.originals if rows is None else rows
        status,thread=self.call(port,"/api/assistant/threads",{"title":"同名会话"})
        self.assertEqual(status,200)
        thread=thread["id"]
        rid=uuid4().hex
        manifest=[{"filename":name,"sha256":digest} for name,_,digest in rows]
        code,reg=self.call(port,f"/api/assistant/threads/{thread}/attachment-batches",
                          {"request_id":rid,"instruction":prompt,"expected":len(rows),"files":manifest})
        self.assertEqual(code,201,reg)
        task="/api/tasks/"+reg["batch_id"]
        for i,(name,raw,_) in enumerate(rows):
            code,data=self.call(port,task+"/files",{"event_id":f"{rid}:{i}","filename":name,
                                                  "data":b64encode(raw).decode()})
            self.assertEqual(code,200,data)
        deadline=monotonic()+5
        while monotonic()<deadline:
            code,current=self.call(port,task)
            self.assertEqual(code,200)
            if current["state"] in ("complete","failed"):
                self.assertEqual(current["state"],"complete",current)
                return task,thread,current["result"]
            sleep(.02)
        self.fail("real worker did not settle")

    def exact(self, task, selected, slot, table, row, value):
        name,_,digest=selected
        return {"kind":"word_table","field":FIELD,"value":value,
                "text":f"正文第 {table} 张表，第 {row} 行（字段第 1 列 / 值第 2 列）\n字段：{FIELD}\n值：{value}",
                "word_table_locator":{"task_id":task.split("/")[-1],"attachment":slot,
                    "filename":name,"sha256":digest,"table":table,"row":row,
                    "field_column":1,"value_column":2}}

    def test_confirmed_row_same_name_conflict_and_cold_restart_exact(self):
        # Another actual Word original shares a basename, but its target
        # appears at a different physical table/row and different value.
        other = src(self.name,stock_table((("Field","Value"),(FIELD,"Birch-849"))))
        with running_service(self.path) as port:
            task,_,result=self.start(port,(self.originals[0],self.table,other))
            self.assertIn("未选择其中任何一份",result["text"])
            expected1=self.exact(task,self.table,2,2,3,VALUE)
            expected2=self.exact(task,other,3,1,2,"Birch-849")
            self.assertEqual(self.call(port,task+"/sources/1",{}),(200,expected1))
            self.assertEqual(self.call(port,task+"/sources/2",{}),(200,expected2))
            self.assertEqual(self.call(port,task+"/sources/1",{},origin=False)[0],403)
            self.assertEqual(self.call(port,task+"/sources/1",{"row":2})[0],400)
            self.assertEqual(self.call(port,task+"/sources/1/download",{})[0],415)
            self.assertEqual(self.call(port,task+"/sources/1")[0],404)
            self.assertEqual(self.call(port,task+"/sources/0",{}),
                             (200,{"text":FIELD+": "+VALUE}))
            other_task,_,_=self.start(port)
            other_preview=self.exact(other_task,self.table,2,2,3,VALUE)
            self.assertEqual(self.call(port,other_task+"/sources/1",{}),(200,other_preview))
        with running_service(self.path) as port:
            self.assertEqual(self.call(port,task+"/sources/1",{}),(200,expected1))
            self.assertEqual(self.call(port,task+"/sources/2",{}),(200,expected2))
            self.assertEqual(self.call(port,task)[1]["result"],result)
            self.model.assert_not_called()

    def test_full_batch_missing_ambiguous_and_generic_no_partial_rows(self):
        a,b,c=self.originals
        twice=src(self.name,stock_table((("Field","Value"),(FIELD,VALUE),(FIELD,VALUE))))
        absent=src(self.name,stock_table((("Field","Value"),("Other",VALUE))))
        with running_service(self.path) as port:
            for rows,prompt in (((a,b,book(cols(9,"Other",VALUE))),Q),
                                 ((a,twice,c),Q),((a,absent,c),Q),
                                 (self.originals,"Summarize the records.")):
                with self.subTest(prompt=prompt,rows=len(rows)):
                    task,_,result=self.start(port,rows,prompt)
                    code,error=self.call(port,task+"/sources/1",{})
                    self.assertEqual(code,409,error)
                    self.assertNotIn(VALUE,json.dumps(error,ensure_ascii=False))
                    self.assertNotIn("word_table_locator",error)
            # Adjacent legacy paragraph and Excel shape are unchanged.
            paragraph=word(FIELD+": "+VALUE,name="plain.docx")
            task,_,_=self.start(port,(a,paragraph,c))
            self.assertEqual(self.call(port,task+"/sources/1",{}),(200,{
                "kind":"docx","text":f"正文第 1 段：{FIELD}: {VALUE}",
                "word_locator":{"task_id":task.split("/")[-1],"attachment":2,
                                "sha256":paragraph[2],"paragraph_count":1}}))
            self.assertEqual(self.call(port,task+"/sources/2",{}),(200,{
                "kind":"xlsx","filename":c[0],"sha256":c[2],"size":len(c[1])}))

    def test_forged_rebinding_cannot_reopen_wrong_or_stale_source(self):
        with running_service(self.path) as port:
            for variant in ("result","registration","other_blob"):
                with self.subTest(variant=variant):
                    task,thread,result=self.start(port)
                    key=task.split("/")[-1]
                    self.assertEqual(self.call(port,task+"/sources/1",{})[0],200)
                    with closing(sqlite3.connect(self.path)) as db,db:
                        if variant=="result":
                            rid,scope,serialized=db.execute("""SELECT r.request_id,b.scope,w.result
                                FROM workbench_chat_batch_requests r JOIN batches b ON b.id=r.batch_id
                                JOIN workbench_tasks w ON w.id=b.id WHERE b.id=?""",(key,)).fetchone()
                            altered={**result,"text":result["text"].replace("第 2 张表","第 1 张表")}
                            self.assertNotEqual(altered["text"],result["text"])
                            altered["typed_inline_field"]=_mixed_field_binding(key,tuple(json.loads(scope)),
                                thread,rid,Q,FIELD,altered)
                            db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",
                                       (json.dumps(altered,ensure_ascii=False),key))
                        elif variant=="registration":
                            db.execute("UPDATE workbench_chat_batch_requests SET manifest='[]' WHERE batch_id=?",(key,))
                        else:
                            a=self.originals[0]
                            db.execute("UPDATE files SET content=? WHERE batch_id=? AND filename=?",
                                       (a[1].replace(b'Lilac',b'Birch'),key,a[0]))
                    code,error=self.call(port,task+"/sources/1",{})
                    self.assertEqual(code,409,error)
                    self.assertNotIn(VALUE,json.dumps(error,ensure_ascii=False))
