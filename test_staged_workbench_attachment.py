"""Synthetic first-party local service, real chat submission, no actual model."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, ChatAttachment, ChatAttachmentBatch, submit_chat_attachments
from openqa_publication import ATTACHMENT_WITHHELD_MODE
from staged_workbench_attachment import Fixture, Selection, StagedWorkbench, question_for
from test_task_alerts import running_httpd


class StagedWorkbenchTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.real = self.enterContext(patch("server.ask_model", side_effect=AssertionError("unexpected model")))
        self.app = self.enterContext(running_httpd(Path(temp)/"fixture.db", model="no-real-model"))
        self.addCleanup(self.real.assert_not_called)
        self.api = AssistantAPI(self.app.server_port)
        self.thread, self.other = (self.api.request(BASE+"/threads", {"title":"合成演练"})["id"] for _ in range(2))
        self.field, self.rid = "接班号", "a"*32
        self.docs = tuple(("同名.txt", (f"类别：演练记录{i}\r\n接班号：R17\r\n备注：留空\r\n").encode())
                          for i in range(3))
        items = tuple(ChatAttachment(str(i),name,data,sha256(data).hexdigest())
                      for i,(name,data) in enumerate(self.docs))
        self.task, _ = submit_chat_attachments(self.api, ChatAttachmentBatch(
            self.thread, question_for(self.field), self.rid, items), [])
        end = monotonic()+5
        while self.api.task(self.task)["state"] != "complete":
            self.assertLess(monotonic(),end)
            sleep(.02)
        self.original = self.api.task(self.task)["result"]
        self.assertEqual(self.original["mode"], ATTACHMENT_WITHHELD_MODE)
        self.pick=Selection(self.thread,self.rid,self.task,"0"*64)
        self.fixture=Fixture.from_authored_txt(self.field,self.docs)
        self.functions=[]
        self.calls=[]
        self.stage=StagedWorkbench(self.app.workbench, enabled=True, fixture=self.fixture,
                selection=lambda:self.pick, fake_provider=self.fake)
        self.trace=[]
        self.app.workbench.db.set_trace_callback(self.trace.append)
        self.addCleanup(self.app.workbench.db.set_trace_callback,None)

    def fake(self, request):
        self.calls.append(request)
        self.assertEqual(request.field,self.field)
        self.assertEqual(tuple((name,body) for name,body,digest in request.originals),self.docs)
        if self.functions:
            return self.functions.pop(0)()
        return self.good()

    def good(self, last=2):
        return json.dumps({"value":"R17", "citations":[
            {"attachment":i,"line":2 if i<3 else last,"quote":"接班号：R17"} for i in range(1,4)]},
            ensure_ascii=False).encode()

    def blob_reads(self):
        return sum("AS original,digest" in sql for sql in self.trace)

    def grant(self):
        ticket=self.stage.begin()
        self.assertIsNotNone(ticket)
        self.assertTrue(self.stage.allow_once(ticket))
        return ticket

    def test_real_ordinary_entry_yields_staged_verified_result_only_after_consent(self):
        self.assertIsNone(StagedWorkbench(self.app.workbench).begin())
        ticket=self.stage.begin()
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual((len(self.calls),self.blob_reads()),(0,0))
        ticket=self.grant()
        self.assertEqual(self.blob_reads(),0)
        result=self.stage.run(ticket)
        self.assertIsNotNone(result)
        self.assertEqual(result["value"],"R17")
        self.assertEqual([x["attachment"] for x in result["citations"]],[1,2,3])
        for cite, (_,body) in zip(result["citations"],self.docs):
            self.assertEqual(body[cite["byte_start"]:cite["byte_end"]].decode(),cite["quote"])
        self.assertEqual((len(self.calls),self.blob_reads()),(1,2))
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual((len(self.calls),self.blob_reads()),(1,2))
        self.assertEqual(self.api.task(self.task)["result"],self.original)

    def test_changed_selection_config_first_party_receipt_and_other_session_never_read(self):
        original=self.pick
        for field,value in (("thread",self.other),("request","b"*32),("generation","9"*64)):
            self.pick=original
            ticket=self.grant()
            self.pick=replace(original,**{field:value})
            self.assertIsNone(self.stage.run(ticket))
            self.pick=original
            self.assertIsNone(self.stage.run(ticket))
        ticket=self.grant()
        self.assertTrue(self.stage.cancel(ticket))
        self.assertIsNone(self.stage.run(ticket))
        with self.app.workbench.lock, self.app.workbench.db as conn:
            conn.execute("UPDATE outbox SET payload='{}' WHERE batch_id=?",(self.task,))
        self.assertIsNone(self.stage.begin())
        self.assertEqual((len(self.calls),self.blob_reads()),(0,0))

    def test_wrong_fixture_or_corrupt_bytes_before_dispatch(self):
        other=Fixture.from_authored_txt(self.field,self.docs[::-1])
        stage=StagedWorkbench(self.app.workbench,enabled=True,fixture=other,
                  selection=lambda:self.pick,fake_provider=self.fake)
        self.assertIsNone(stage.begin())
        ticket=self.grant()
        with self.app.workbench.lock, self.app.workbench.db as conn:
            conn.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id=?",
                         (b"unexpected",self.task,self.rid+":2"))
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual((len(self.calls),self.blob_reads()),(0,1))

    def test_late_scope_change_cancellation_and_invalid_citations_are_not_displayed(self):
        ticket=self.grant()
        self.functions.append(lambda:(self.stage.cancel(ticket),self.good())[1])
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual(self.blob_reads(),1)
        ticket=self.grant()
        self.functions.append(lambda:(setattr(self,"pick",replace(self.pick,generation="e"*64)),self.good())[1])
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual(self.blob_reads(),2)
        ticket=self.grant()
        self.functions.append(lambda:self.good(3))
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual((len(self.calls),self.blob_reads()),(3,4))
        self.assertEqual(self.api.task(self.task)["result"],self.original)

    def test_postdispatch_byte_change_discards_even_wholly_correct_candidate(self):
        ticket=self.grant()
        def drift():
            with self.app.workbench.lock, self.app.workbench.db as conn:
                conn.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id=?",
                       (self.docs[-1][1].replace(b"R17",b"R18"),self.task,self.rid+":2"))
            return self.good()
        self.functions.append(drift)
        self.assertIsNone(self.stage.run(ticket))
        self.assertEqual((len(self.calls),self.blob_reads()),(1,2))

    def test_freely_worded_question_only_exposes_checked_source_excerpts_not_candidate_conclusions(self):
        q = "这几份演练资料里，哪里提到交接？请给我看相关证据。"
        rid = "b"*32
        items = tuple(ChatAttachment(str(i), name, data, sha256(data).hexdigest())
                      for i,(name,data) in enumerate(self.docs))
        batch, _ = submit_chat_attachments(self.api, ChatAttachmentBatch(self.thread, q, rid, items), [])
        end = monotonic()+5
        while self.api.task(batch)["state"] != "complete":
            self.assertLess(monotonic(),end); sleep(.02)
        selected=replace(self.pick,request=rid,task=batch)
        profile=Fixture.for_source_excerpts(q,self.docs)
        def provider(req):
            self.assertIsNone(req.field)
            self.assertEqual(req.question, q)
            self.assertEqual(req.originals[-1][1], self.docs[-1][1])
            doc={"slots":[{"attachment":i,"excerpts":[{"line":2,"quote":"接班号：R17"}]}
                          for i in range(1,4)]}
            if self.functions:
                doc["answer"]="unsupported conclusion"
            return json.dumps(doc).encode()
        stage=StagedWorkbench(self.app.workbench,enabled=True,fixture=profile,
                              selection=lambda:selected,fake_provider=provider)
        ticket=stage.begin()
        self.assertTrue(stage.allow_once(ticket))
        result=stage.run(ticket)
        self.assertIsNotNone(result)
        self.assertEqual(set(result), {"kind","slots"})
        self.assertEqual(result["kind"], "source_excerpts_only")
        self.assertEqual(len(result["slots"]),3)
        self.functions.append(True)
        again=stage.begin()
        self.assertTrue(stage.allow_once(again))
        self.assertIsNone(stage.run(again))
        self.assertEqual(self.api.task(batch)["result"]["mode"],ATTACHMENT_WITHHELD_MODE)
