"""Actual synthetic HTTP/SQLite process-boundary Word pair queue evidence.

No configured model. Own disposable child is stopped before claim or killed
after both genuine Word bytes exist in worker memory, before publication.
Never alter the production worker or read a user's workspace.
"""
from base64 import b64encode
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase

from docx_evidence import read_docx
from record_word_pair import WORD_PAIR_EXAMPLE
from test_proposal_http import local_app
import test_word_pair_workbench as fixtures

BASE="/api/assistant"
DOCS=fixtures.DOCS
NAME=fixtures.SAME_NAME
RID1="1a"*16
RID2="2b"*16
ROOT=Path(__file__).resolve().parent

CHILD=r"""
from pathlib import Path
import hashlib,json,sys
from threading import Event,Thread
import server
from record_word_pair import WordPairRequest
db,ready,marker,mode=map(Path,sys.argv[1:5])
def no_model(*args,**kwargs):
    raise AssertionError("fixture cannot invoke a provider")
server.ask_model=no_model
if str(mode)=="queued":
    # No application write or returned pretend claim. The real HTTP stage
    # and sealed Inbox/outbox transaction run before the service stops.
    server.Workbench._claim=lambda self: None
elif str(mode)=="generated":
    original=WordPairRequest.outputs
    def hold(request,task,*,expected):
        pair,pending=original(request,task,expected=expected)
        proof={"task":task,"sha256":[hashlib.sha256(d.content).hexdigest() for d in pair],
               "pending":pending}
        tmp=marker.with_suffix(".tmp")
        tmp.write_text(json.dumps(proof),encoding="ascii");tmp.replace(marker)
        Event().wait()  # parent owns this one child and crashes it here
        return pair,pending
    WordPairRequest.outputs=hold
else:
    raise AssertionError("invalid fixture mode")
def publish(app):
    def stop_on_eof():
        sys.stdin.buffer.read(1);app.shutdown()
    Thread(target=stop_on_eof,daemon=True).start()
    tmp=ready.with_suffix(".tmp");tmp.write_text(str(app.server_port),encoding="ascii");tmp.replace(ready)
server.serve(db,0,on_ready=publish)
"""


@contextmanager
def gated_app(db, mode):
    if mode not in ("queued","generated"):
        raise ValueError("unrecognized fixture mode")
    with TemporaryDirectory() as control:
        ready, marker = Path(control)/"port", Path(control)/"generated.json"
        log=Path(control)/"child.log"
        with log.open("wb") as output, subprocess.Popen(
                [sys.executable,"-X","utf8","-u","-c",CHILD,str(db),str(ready),str(marker),mode],
                cwd=ROOT,stdin=subprocess.PIPE,stdout=output,stderr=subprocess.STDOUT) as child:
            began=monotonic()
            complete=False
            try:
                while not ready.is_file():
                    if child.poll() is not None or monotonic()-began>8:
                        raise AssertionError("disposable Word queue fixture failed to start: "+log.read_text(
                            encoding="utf-8",errors="replace")[-1000:])
                    sleep(.025)
                if monotonic()-began>8:
                    raise AssertionError("late fixture startup")
                yield int(ready.read_text(encoding="ascii")), marker, child
                complete=True
            finally:
                if complete and child.poll() is not None:
                    if not child.stdin.closed:child.stdin.close()
                    raise AssertionError("owned fixture exited before the intended stop boundary")
                if mode=="queued" and complete:
                    child.stdin.close()
                    try:
                        result=child.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        child.kill();child.wait(timeout=5)
                        raise AssertionError("queued fixture did not shut down")
                    if result!=0:
                        raise AssertionError("queued fixture failed during shutdown")
                elif child.poll() is None:
                    # Only the Popen child constructed by this fixture.
                    # Never signal an inferred or external process.
                    child.kill()
                    result=child.wait(timeout=5)
                    if complete and mode=="generated" and result==0:
                        raise AssertionError("generated fixture did not end by deliberate process interruption")
                if not child.stdin.closed:
                    child.stdin.close()


class WordPairQueueRestart(TestCase):
    def setUp(self):
        self.db=Path(self.enterContext(TemporaryDirectory())).resolve()/"fixture.sqlite"
        self.sources=[{"filename":NAME,"sha256":sha256(raw).hexdigest()} for raw in DOCS]

    call=fixtures.WordPairWorkbench.call
    thread=fixtures.WordPairWorkbench.thread
    scope=staticmethod(fixtures.WordPairWorkbench.scope)
    slot=fixtures.WordPairWorkbench.slot
    links=fixtures.WordPairWorkbench.links
    result=fixtures.WordPairWorkbench.result

    def new_batch(self,port,thread,rid,status=201,*,manifest=None):
        code,row,_=self.call(port,self.scope(thread,"attachment-batches"),{
            "request_id":rid,"instruction":WORD_PAIR_EXAMPLE,"expected":len(DOCS),
            "files":self.sources if manifest is None else manifest})
        self.assertEqual(code,status,row)
        return row

    def upload(self,port,task,rid,index,*,raw=None,status=200):
        code,row,_=self.call(port,f"/api/tasks/{task}/files",{
            "event_id":f"{rid}:{index}","filename":NAME,
            "data":b64encode(DOCS[index] if raw is None else raw).decode("ascii")})
        self.assertEqual(code,status,row)
        return row

    def enqueue(self,port,thread,rid):
        task=self.new_batch(port,thread,rid)["batch_id"]
        for i in range(len(DOCS)):
            self.assertEqual(self.upload(port,task,rid,i)["ready"],i+1)
        return task

    def rows(self,sql,args=()):
        with closing(sqlite3.connect(self.db.as_uri()+"?mode=ro",uri=True)) as db:
            return db.execute(sql,args).fetchall()

    def slots(self,task,rid):
        rows=self.rows("SELECT event_id,filename,digest,content FROM files WHERE batch_id=? ORDER BY seq",(task,))
        self.assertEqual(rows,[(f"{rid}:{i}",NAME,self.sources[i]["sha256"],raw) for i,raw in enumerate(DOCS)])
        outbox,=self.rows("SELECT payload FROM outbox WHERE batch_id=?",(task,))
        sealed=json.loads(outbox[0])
        self.assertEqual(sealed,{"batch_id":task,"instruction":WORD_PAIR_EXAMPLE,
            "files":[{"event_id":f"{rid}:{i}",**source} for i,source in enumerate(self.sources)]})

    def no_pair(self,port,thread,task):
        for i in (1,2):
            self.assertEqual(self.slot(port,thread,task,i)[0],404)
        self.assertEqual(self.rows("SELECT task_id FROM workbench_word_pairs WHERE task_id=?",(task,)),[])

    def outcome(self,task):
        return self.rows("SELECT b.state,w.outcome,w.result,w.error FROM batches b JOIN workbench_tasks w ON b.id=w.id WHERE b.id=?",(task,))[0]

    def notices(self,task):
        return self.rows("SELECT id,task_id,outcome,state FROM assistant_task_alerts WHERE task_id=?",(task,))

    def verify_pair(self,port,owner,other,task,rid):
        result=self.result(port,task)
        self.assertEqual(result["result"]["files"],self.sources)
        self.slots(task,rid)
        outputs=[]
        for i in (1,2):
            code,raw,headers=self.slot(port,owner,task,i)
            self.assertEqual(code,200)
            self.assertEqual(headers.get("Content-Disposition"),f"attachment; filename=document-{i}.docx")
            self.assertEqual(self.slot(port,other,task,i)[0],404)
            outputs.append(raw)
        self.assertNotEqual(*outputs)
        report,followup=map(read_docx,outputs)
        self.assertEqual((report[0],followup[0]),("原文核对报告","待复核清单"))
        self.assertIn("附件 1 · 同名.txt · 第 1 行 · 原文字段值：合成甲",report)
        self.assertIn("附件 3 · 同名.txt · 第 1 行 · 原文字段值：合成丙",report)
        self.assertIn("附件 2 · 同名.txt：请补齐原件中的字段。",followup)
        self.assertFalse(any("合成甲" in line or "合成丙" in line for line in followup))
        self.assertFalse(any("不得串入结果" in line for line in (*report,*followup)))
        self.assertEqual(self.rows("SELECT first,second FROM workbench_word_pairs WHERE task_id=? AND assistant_thread_id=?",
                                   (task,owner)),[tuple(outputs)])
        self.assertEqual(self.notices(task),[("task:"+task,task,"complete","unread")])
        return outputs

    def test_complete_sealed_queue_survives_process_stop_same_id_one_pair_one_notice(self):
        with gated_app(self.db,"queued") as (port,marker,child):
            owner,other=self.thread(port),self.thread(port)
            task=self.new_batch(port,owner,RID1)["batch_id"]
            self.upload(port,task,RID1,0)
            # Same filename, wrong original in another explicit slot.
            self.upload(port,task,RID1,1,raw=DOCS[2],status=409)
            self.upload(port,task,RID1,1)
            self.upload(port,task,RID1,2)
            self.assertFalse(marker.exists())
            self.assertEqual(self.call(port,f"/api/tasks/{task}")[1]["state"],"queued")
            self.assertEqual(self.links(port,owner),[{"task_id":task,"state":"queued","inline":True}])
            self.no_pair(port,owner,task)
            self.slots(task,RID1)
            self.assertEqual(self.notices(task),[])
        self.assertEqual(self.outcome(task),("queued",None,None,None))
        with local_app(self.db) as port:
            outputs=self.verify_pair(port,owner,other,task,RID1)
            self.assertEqual(self.links(port,owner),[{"task_id":task,"state":"complete","inline":True,"word_pair":True}])
            self.assertEqual(self.links(port,other),[])
            self.assertEqual(self.new_batch(port,owner,RID1,status=200)["batch_id"],task)
            self.new_batch(port,other,RID1,status=409)
            self.new_batch(port,owner,RID1,status=409,manifest=list(reversed(self.sources)))
            self.upload(port,task,RID1,2)
            self.upload(port,task,RID1,2,raw=DOCS[0],status=409)
            self.assertEqual(self.call(port,BASE+"/alerts",{"id":"task:"+task,"dismiss":True})[0],200)
        # No automatic repeat, no slot change, no resurrection of notice.
        with local_app(self.db) as port:
            for i,raw in enumerate(outputs,1):
                self.assertEqual(self.slot(port,owner,task,i)[:2],(200,raw))
            self.assertEqual(self.call(port,BASE)[1]["alerts"],[])
            self.assertEqual(self.notices(task),[("task:"+task,task,"complete","dismissed")])
            self.slots(task,RID1)
            self.assertEqual(self.rows("SELECT task_id FROM workbench_word_pairs"),[(task,)])

    def test_actual_crash_after_two_words_generated_then_explicit_restage_preserves_slots(self):
        with gated_app(self.db,"generated") as (port,marker,child):
            owner,other=self.thread(port),self.thread(port)
            task=self.enqueue(port,owner,RID1)
            until=monotonic()+8
            while not marker.is_file() and monotonic()<until:
                self.assertIsNone(child.poll(),"worker fixture exited early")
                sleep(.025)
            self.assertTrue(marker.is_file(),"actual paired document generator did not finish")
            proof=json.loads(marker.read_text(encoding="ascii"))
            self.assertEqual(proof["task"],task)
            self.assertEqual(proof["pending"],1)
            self.assertEqual(len(proof["sha256"]),2)
            self.assertNotEqual(*proof["sha256"])
            self.assertEqual(self.outcome(task),("queued","running",None,None))
            self.assertEqual(self.notices(task),[])
            self.no_pair(port,owner,task)
        self.assertEqual(self.outcome(task),("queued","running",None,None))
        with local_app(self.db) as port:
            failed=self.result(port,task,state="failed")
            self.assertIn("上次服务中断",failed["error"])
            self.no_pair(port,owner,task)
            self.assertEqual(self.notices(task),[("task:"+task,task,"failed","unread")])
            self.slots(task,RID1)
            # Re-registering the original ID only returns the interrupted
            # task; no automatic retry or publication. A deliberate new
            # request ID and all original exact slots is required to restage.
            self.assertEqual(self.new_batch(port,owner,RID1,status=200)["batch_id"],task)
            self.assertEqual(self.result(port,task,state="failed"),failed)
            retry=self.enqueue(port,owner,RID2)
            self.assertNotEqual(retry,task)
            outputs=self.verify_pair(port,owner,other,retry,RID2)
            self.no_pair(port,owner,task);self.slots(task,RID1)
            self.assertEqual(self.notices(task),[("task:"+task,task,"failed","unread")])
            self.assertEqual(self.rows("SELECT task_id FROM workbench_word_pairs"),[(retry,)])
        with local_app(self.db) as port:
            self.no_pair(port,owner,task)
            for i,raw in enumerate(outputs,1):
                self.assertEqual(self.slot(port,owner,retry,i)[:2],(200,raw))
            self.assertEqual(self.notices(task),[("task:"+task,task,"failed","unread")])
            self.assertEqual(self.notices(retry),[("task:"+retry,retry,"complete","unread")])

    def test_corrupted_same_name_raw_slot_in_durable_queue_cannot_publish_pair(self):
        with gated_app(self.db,"queued") as (port,marker,child):
            owner,other=self.thread(port),self.thread(port)
            task=self.enqueue(port,owner,RID1)
            self.slots(task,RID1)
        # Test-only corrupt cold fixture: same filename, same event ID and
        # metadata digest, but bytes from a different original slot.
        with closing(sqlite3.connect(self.db,isolation_level=None)) as db:
            self.assertEqual(db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id=?",
                                        (DOCS[2],task,f"{RID1}:0")).rowcount,1)
        with local_app(self.db) as port:
            failure=self.result(port,task,state="failed")
            self.assertIn("完整性",failure["error"])
            self.no_pair(port,owner,task)
            self.no_pair(port,other,task)
            self.assertEqual(self.notices(task),[("task:"+task,task,"failed","unread")])
        with local_app(self.db) as port:
            self.assertEqual(self.result(port,task,state="failed"),failure)
            self.no_pair(port,owner,task)
            self.assertEqual(self.notices(task),[("task:"+task,task,"failed","unread")])
