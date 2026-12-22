"""Positive/negative controls for a real first-party batch + its one-shot fake wire."""
from concurrent.futures import ThreadPoolExecutor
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
from staged_workbench_attachment import CandidateInput, Fixture, Selection, StagedWorkbench
from staged_attachment_loopback import MODEL, SyntheticAttachmentPeer, WireRefused, strict_content
from test_task_alerts import running_httpd


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def envelope(content):
    return {"model":MODEL, "choices":[{"index":0, "finish_reason":"stop",
                                        "message":{"role":"assistant", "content":content}}]}


def h(b):
    return sha256(b).hexdigest()


FIELD = "样品号"
DOCS = tuple(("同名.txt", f"\ufeff次序：{n}\r\n样品号：E17\r\n".encode()) for n in range(3))
FIXTURE = Fixture.from_authored_txt(FIELD,DOCS)
INPUT = CandidateInput(FIELD,FIXTURE.question,tuple((n,b,h(b)) for n,b in DOCS))
RAW = " \n" + encode({"value":"E17","citations":[{"attachment":i,"line":2,"quote":"样品号：E17"}
                                                 for i in range(1,4)]}).decode() + "\n\t"
ENV = encode(envelope(RAW))


class StrictResponse(TestCase):
    def test_exact_bytes_no_strip_and_envelope_escape_does_not_change_content(self):
        self.assertEqual(strict_content(ENV),RAW.encode())
        self.assertEqual(strict_content(json.dumps(envelope(RAW),ensure_ascii=True).encode()),RAW.encode())

    def test_ambiguous_finish_role_model_choice_number_or_tools_never_count(self):
        invalid = []
        for reason in (None,"length","tool_calls","STOP",False):
            e = envelope(RAW)
            e["choices"][0]["finish_reason"] = reason
            invalid.append(e)
        e = envelope(RAW)
        del e["choices"][0]["finish_reason"]
        invalid.append(e)
        for f,v in (("index",True),("index",1),("extra","answer")):
            e=envelope(RAW)
            e["choices"][0][f]=v
            invalid.append(e)
        for f,v in (("role","tool"),("content",["a"]),("refusal","no"),("tool_calls",[])):
            e=envelope(RAW)
            e["choices"][0]["message"][f]=v
            invalid.append(e)
        for choices in ([],envelope(RAW)["choices"]*2,None):
            invalid.append(dict(envelope(RAW),choices=choices))
        invalid.append(dict(envelope(RAW),model="different"))
        for e in invalid:
            with self.subTest(e=e), self.assertRaises(WireRefused):
                strict_content(encode(e))

    def test_bad_wire_encoding_trailing_text_empty_embedded_duplicates_and_oversize(self):
        cases = [b"\xef\xbb\xbf"+ENV,b"\xff",ENV+b"\nexplanation", ENV[:-1],ENV+ENV,
                 ENV.replace(b'"content":',b'"content":"old","content":'),
                 ENV.replace(b'"model":',b'"model":null,"model":'),
                 ENV.replace(b'"index":0',b'"index":NaN'),
                 encode(envelope("  \n")), encode(envelope("x"*32769)),
                 json.dumps(envelope("\ud800")).encode()]
        for i,c in enumerate(cases):
            with self.subTest(i=i), self.assertRaises(WireRefused):
                strict_content(c)

    def test_single_use_success_closure_and_digest_boundaries(self):
        with SyntheticAttachmentPeer(FIXTURE,ENV) as peer:
            self.assertEqual(peer.exchange(INPUT),RAW.encode())
            r=peer.receipt
            self.assertEqual(r.slots, tuple((i,n,h(b)) for i,(n,b) in enumerate(DOCS,1)))
            self.assertEqual((r.response_sha256,r.response_bytes),(h(ENV),len(ENV)))
            self.assertEqual((r.content_sha256,r.content_bytes),(h(RAW.encode()),len(RAW.encode())))
            with self.assertRaises(WireRefused):
                peer.exchange(INPUT)
        with self.assertRaises(WireRefused):
            peer.__enter__()
        self.assertEqual(peer.requests,1)

    def test_malformed_reply_burns_one_attempt_no_fallback(self):
        with SyntheticAttachmentPeer(FIXTURE,b'{"choices":[]}') as peer:
            for _ in range(2):
                with self.assertRaises(WireRefused):
                    peer.exchange(INPUT)
            self.assertEqual(peer.requests,1)
            self.assertIsNone(peer.receipt)

    def test_mismatched_snapshot_question_field_or_bytes_no_http(self):
        swapped = tuple(reversed(INPUT.originals))
        name,raw,digest = INPUT.originals[0]
        changed = raw.replace(b"E17",b"X18")
        for case in (replace(INPUT,question="other"),replace(INPUT,field="other"),
                     replace(INPUT,originals=swapped), replace(INPUT,originals=INPUT.originals[:2]),
                     replace(INPUT,originals=((name,changed,digest),*INPUT.originals[1:])),
                     replace(INPUT,originals=((name,changed,h(changed)),*INPUT.originals[1:]))):
            with SyntheticAttachmentPeer(FIXTURE,ENV) as peer:
                with self.assertRaises(WireRefused):
                    peer.exchange(case)
                self.assertEqual((peer.requests,peer.receipt),(0,None))


class FirstPartyWire(TestCase):
    def test_original_single_task_to_local_exchange_to_owner_receipt_with_no_ambient_model(self):
        # Ordinary submit helper and real HTTP/SQLite; only the separately
        # enabled review host is synthetic. No provider attached to startup.
        tmp = self.enterContext(TemporaryDirectory())
        spy=self.enterContext(patch("server.ask_model",side_effect=AssertionError("real model called")))
        app=self.enterContext(running_httpd(Path(tmp)/"db.sqlite",model="no-real-model"))
        api=AssistantAPI(app.server_port)
        thread=api.request(BASE+"/threads",{"title":"本地合成核对"})["id"]
        req_id="4"*32
        files=tuple(ChatAttachment(str(i),n,b,h(b)) for i,(n,b) in enumerate(DOCS))
        task,_=submit_chat_attachments(api, ChatAttachmentBatch(thread,FIXTURE.question,req_id,files),[])
        until=monotonic()+5
        while api.task(task)["state"] != "complete":
            self.assertLess(monotonic(),until)
            sleep(.02)
        ordinary=api.task(task)["result"]
        self.assertEqual(ordinary["mode"],ATTACHMENT_WITHHELD_MODE)
        pick=Selection(thread, req_id, task,"b"*64)
        with SyntheticAttachmentPeer(FIXTURE,ENV) as peer:
            stage=StagedWorkbench(app.workbench,enabled=True,fixture=FIXTURE,selection=lambda:pick,
                                  fake_provider=peer.exchange)
            t=stage.begin()
            self.assertEqual(peer.requests,0)
            self.assertTrue(stage.allow_once(t))
            with ThreadPoolExecutor(max_workers=1) as pool:
                handle=pool.submit(stage.run_for_view,t).result(6)
            self.assertIsNotNone(handle)
            displayed=[]
            self.assertTrue(stage.present(handle,displayed.append))
            self.assertFalse(stage.present(handle,displayed.append))
            self.assertEqual(len(displayed),1)
            self.assertEqual(displayed[0]["value"],"E17")
            self.assertEqual([(x["attachment"],x["filename"],x["sha256"]) for x in
                              displayed[0]["citations"]], list(peer.receipt.slots))
            self.assertEqual((peer.requests,peer.receipt.content_sha256),(1,h(RAW.encode())))
            self.assertEqual(peer.receipt.response_sha256,h(ENV))
            self.assertEqual(api.task(task)["result"],ordinary)
            self.assertEqual(peer.requests,1)
        spy.assert_not_called()
