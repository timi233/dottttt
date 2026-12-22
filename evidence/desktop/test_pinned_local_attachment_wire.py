"""Synthetic buffers and isolated owned HTTP stub only; no llama process/assets."""
import base64
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
from unittest import TestCase, skipUnless
from unittest.mock import patch

from native_attachment_review import CandidateInput
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"local-model"), *sys.path]):
    from openqa_runner import canonical
    from openqa_slot_identity_v2 import prepare_case
    from openqa_source_pack import SourceBytes,SourceReceipt,manifest_identity
    from evidence.desktop import pinned_local_attachment_wire as w

def h(b): return sha256(b).hexdigest()
DOCS=(("same.txt",b"Note: prior\nOwner: S17\n"),("same.txt",b"Owner: T12"),("same.txt",b"Source: current\n"))
ORIG=tuple((n,b,h(b)) for n,b in DOCS)
MAN=tuple((n,d) for n,_,d in ORIG)
Q="Which owner do the records support?"
SRC=tuple(SourceReceipt(i,n,len(b),d) for i,(n,b,d) in enumerate(ORIG,1))
BL=tuple(SourceBytes(i,b) for i,(_,b,_) in enumerate(ORIG,1))
PREP=prepare_case(Q,SRC,BL,expected_manifest_sha256=manifest_identity(SRC))
REQ=CandidateInput(None,Q,ORIG)
@dataclass(frozen=True)
class WireRequest:
    field: str | None
    question: str
    originals: tuple
    claim_send: object

def permit(*, decision=True, trace=None):
    used=[]
    def claim_send():
        if trace is not None: trace.append("claim")
        if used: return False
        used.append(True)
        return decision
    return WireRequest(None,Q,ORIG,claim_send)

PIN=PREP["request_sha256"]
CONTENT=' \n{"status":"not-a-gold-answer","claims":[]}\t\n'
def envelope():
    return dict(id="chatcmpl-synthetic-42",object="chat.completion",created=1,model=w._ALIAS,
                choices=[dict(index=0,finish_reason="stop",message=dict(role="assistant",content=CONTENT))],
                usage=dict(prompt_tokens=16,completion_tokens=13,total_tokens=29),
                system_fingerprint="b8250-synthetic",timings=dict(prompt_ms=15.3,predicted_ms=37.0))
RAW=canonical(envelope())

class Envelope(TestCase):
    def test_pinned_v2_and_physical_slots_no_gold_and_no_extra_messages(self):
        body=w._packet(REQ,Q,MAN,PIN)
        payload=json.loads(body)
        self.assertEqual(len(payload["messages"]),2)
        self.assertEqual(payload["messages"][1]["content"].encode(),canonical(PREP["request"]))
        self.assertEqual(h(canonical(PREP["request"])),PIN)
        docs=PREP["request"]["originals"]
        self.assertEqual([(d["slot"],d["name"]) for d in docs],[(1,"same.txt"),(2,"same.txt"),(3,"same.txt")])
        self.assertNotIn(CONTENT.encode(),body)
        self.assertEqual((payload["temperature"],payload["seed"],payload["max_tokens"],payload["stream"]),(0,7,1536,False))

    def test_changed_or_reordered_originals_or_question_never_match_the_pin(self):
        new=ORIG[0][1].rstrip(b"\n")
        # Even a trailing LF omitted by the line renderer changes the v2 manifest.
        docs=((ORIG[0][0],new,h(new)),*ORIG[1:])
        for q, raws in ((Q,docs),(Q,ORIG[::-1]),(Q+"?",ORIG)):
            with self.assertRaises(ValueError):
                w._packet(CandidateInput(None,q,raws),q,tuple((n,d) for n,_,d in raws),PIN)

    def test_nonsemantic_candidate_content_preserved_and_usage_cross_checked(self):
        self.assertEqual(w._content(RAW),(CONTENT.encode(),16,13))
        for e in (dict(envelope(),choices=[]),dict(envelope(),object="chat.completion.chunk"),
                  dict(envelope(),model="other"),dict(envelope(),choices=envelope()["choices"]*2)):
            with self.assertRaises(ValueError): w._content(canonical(e))
        for k,val in (("prompt_tokens",True),("completion_tokens",1537),("total_tokens",20)):
            e=envelope();e["usage"][k]=val
            with self.assertRaises(ValueError): w._content(canonical(e))

    def test_truncation_missing_finish_tools_reasoning_ambiguous_json(self):
        for k,val in (("finish_reason",None),("finish_reason","length"),("finish_reason","tool_calls"),
                      ("index",False),("delta",{})):
            e=envelope();e["choices"][0][k]=val
            with self.assertRaises(ValueError): w._content(canonical(e))
        e=envelope();del e["choices"][0]["finish_reason"]
        with self.assertRaises(ValueError): w._content(canonical(e))
        for extra in ("reasoning_content","tool_calls","refusal"):
            e=envelope();e["choices"][0]["message"][extra]="unverified"
            with self.assertRaises(ValueError): w._content(canonical(e))
        for raw in (b"\xff", RAW[:-1],RAW+RAW,RAW.replace(b'"finish_reason":',b'"finish_reason":"length","finish_reason":')):
            with self.assertRaises(ValueError): w._content(raw)

_STUB = r"""
import base64,hashlib,sys
from http.server import HTTPServer,BaseHTTPRequestHandler
class Stub(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        raw=self.rfile.read(int(self.headers["Content-Length"]))
        print(self.path,hashlib.sha256(raw).hexdigest(),flush=True)
        if sys.argv[2]=="299":
            import time
            time.sleep(2)
        content=base64.b64decode(sys.argv[1])
        self.send_response(int(sys.argv[2]))
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(content)))
        if sys.argv[2] == "302": self.send_header("Location","http://127.0.0.1:1/never")
        self.end_headers()
        self.wfile.write(content)
class Server(HTTPServer):
    def get_request(self):
        s, peer=super().get_request()
        if sys.argv[2]=="297":
            import socket
            print("accepted; HTTP bytes at close: "+("nonzero" if s.recv(1,socket.MSG_PEEK) else "zero"),flush=True)
        return s,peer
with Server(("127.0.0.1",0),Stub) as server:
    print(server.server_port,flush=True)
    server.serve_forever()
"""

@skipUnless(sys.platform=="linux" and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),
            "requires a fresh private network namespace and trusted parent namespace fd")
class LocalWire(TestCase):
    def child(self,raw=RAW,status=200):
        p=subprocess.Popen([sys.executable,"-BS","-c",_STUB,base64.b64encode(raw).decode(),str(status)],
                           stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        def clean():
            p.terminate();p.wait(3);p.stdout.close()
        self.addCleanup(clean)
        return p,int(p.stdout.readline().strip())

    def setup_session(self,p,pinned_port,pins=(PIN,),*,structured_wire_pins=None):
        # Only these two checks and the command/executable/model identities
        # are substituted for this fake server. No real model files are used.
        # Actual namespace, kernel TCP peer ownership, one-shot checks, HTTP,
        # manifests and b8250-shaped application response checks all run.
        self.enterContext(patch.object(w,"_asset_stamps",return_value=()))
        self.enterContext(patch.object(w.pinned,"verified_assets"))
        self.enterContext(patch.object(w,"_inspect_child",return_value=pinned_port))
        s=w.PinnedSession(p,Path("/synthetic-only"),request_pins=pins,deadline=monotonic()+8,
                          structured_wire_pins=structured_wire_pins,
                          parent_netns_fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"]))
        self.addCleanup(s.close)
        return s

    def test_connected_owned_process_single_request_without_answer_bank_and_candidate_receipt(self):
        p,port=self.child()
        session=self.setup_session(p,port)
        case=session.for_case(Q,MAN,PIN)
        self.assertTrue(session.owns_case(case))
        called=[]
        self.assertEqual(case.exchange(permit(trace=called)),CONTENT.encode())
        self.assertEqual(called,["claim"])
        self.assertEqual(case.raw_request,w._packet(REQ,Q,MAN,PIN))
        self.assertFalse(session.owns_case(case))
        self.assertEqual(case.raw_envelope,RAW)
        self.assertEqual(case.raw_content,CONTENT.encode())
        r=case.receipt
        self.assertEqual(h(case.raw_request),r.request_sha256)
        self.assertEqual(p.stdout.readline().strip(),"/v1/chat/completions "+r.request_sha256)
        self.assertEqual((r.v2_request_sha256,r.envelope_sha256,r.candidate_sha256),(PIN,h(RAW),h(CONTENT.encode())))
        self.assertEqual((r.envelope_bytes,r.candidate_bytes,r.completion_tokens),(len(RAW),len(CONTENT.encode()),13))
        self.assertEqual(r.slots,tuple((i,*m) for i,m in enumerate(MAN,1)))
        with self.assertRaises(w.Refused):case.exchange(permit())
        with self.assertRaises(w.Refused):session.for_case(Q,MAN,PIN)

    def test_same_alias_other_process_rejected_before_any_data(self):
        p,port=self.child()
        wrong,other_port=self.child()
        session=self.setup_session(p,other_port)
        case=session.for_case(Q,MAN,PIN)
        with self.assertRaises(w.Refused):case.exchange(permit())
        self.assertIsNone(case.raw_envelope)
        self.assertIsNone(case.receipt)
        from select import select
        self.assertEqual(select([p.stdout,wrong.stdout],[],[],.05)[0],[])
        self.assertNotEqual(port,other_port)

    def test_bad_json_retained_as_transport_not_stop_or_application_result(self):
        raw=b'{"choices":[]}'
        p,port=self.child(raw)
        case=self.setup_session(p,port).for_case(Q,MAN,PIN)
        with self.assertRaises(ValueError): case.exchange(permit())
        self.assertEqual(case.raw_envelope,raw)
        self.assertEqual(case.raw_request,w._packet(REQ,Q,MAN,PIN))
        self.assertIsNone(case.receipt)
        with self.assertRaises(w.Refused): case.exchange(permit())

    def test_redirect_never_followed_never_retried(self):
        p,port=self.child(status=302)
        case=self.setup_session(p,port).for_case(Q,MAN,PIN)
        with self.assertRaises(w.Refused):case.exchange(permit())
        self.assertIsNone(case.receipt)
        self.assertIsNone(case.raw_envelope)
        self.assertTrue(p.stdout.readline().startswith("/v1/chat/completions "))
        with self.assertRaises(w.Refused):case.exchange(permit())

    def test_closed_session_and_unissued_case_cannot_send(self):
        p,port=self.child()
        s=self.setup_session(p,port)
        real=s.for_case(Q,MAN,PIN)
        fake=w.PinnedCase(s,Q,MAN,PIN)
        self.assertFalse(s.owns_case(fake))
        with self.assertRaises(w.Refused):fake.exchange(permit())
        s.close()
        with self.assertRaises(w.Refused):real.exchange(permit())
        from select import select
        self.assertEqual(select([p.stdout],[],[],.05)[0],[])

    def test_verifier_rejects_unowned_namespace_and_unverified_synthetic_assets(self):
        from tempfile import TemporaryDirectory
        p,port=self.child()
        with TemporaryDirectory() as tmp:
            assets=Path(tmp)
            rt=assets/"bin"/"llama-b8250"
            rt.mkdir(parents=True)
            for f in (rt/"llama-server",assets/"model.gguf",assets/"runner.tgz"):
                f.write_bytes(b"not-a-model-or-runtime")
            # Even the correct namespace with a real developer-owned Popen is
            # insufficient. The child and pinned model/runtime must match.
            with self.assertRaises(ValueError):
                w._inspect_child(p,assets,w._asset_stamps(assets),int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"]))
            with self.assertRaises(ValueError):
                w.PinnedSession(p,assets,request_pins=(PIN,),deadline=monotonic()+6,
                               parent_netns_fd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"]))
            here=os.open("/proc/self/ns/net",os.O_RDONLY)
            try:
                with self.assertRaises(w.Refused):
                    w.PinnedSession(p,assets,request_pins=(PIN,),deadline=monotonic()+6,parent_netns_fd=here)
            finally: os.close(here)

    def test_wall_clock_budget_stops_a_nonanswering_accepted_socket(self):
        from http.client import HTTPException
        p,port=self.child(status=299)
        s=self.setup_session(p,port)
        s._end=monotonic()+.3
        case=s.for_case(Q,MAN,PIN)
        begin=monotonic()
        with self.assertRaises((w.Refused,HTTPException,OSError)):case.exchange(permit())
        self.assertLess(monotonic()-begin,1.6)
        self.assertIsNone(case.receipt)
        self.assertFalse(s.owns_case(case))

    def test_full_pristine_plan_requires_exact_order_and_uncalled_cases(self):
        p,port=self.child()
        pins=(PIN,*(h(str(i).encode()) for i in range(17)))
        s=self.setup_session(p,port,pins)
        self.assertTrue(s.matches_plan(pins))
        self.assertFalse(s.matches_plan(pins[::-1]))
        self.assertFalse(s.matches_plan(pins[:-1]))
        self.assertFalse(s.matches_plan(list(pins)))
        c=s.for_case(Q,MAN,PIN)
        self.assertFalse(s.matches_plan(pins))
        self.assertTrue(s.owns_case(c))
        s.close()
        self.assertFalse(s.matches_plan(pins))
        self.assertFalse(s.owns_case(c))


    def test_revoked_at_final_send_gate_after_socket_accept_sends_zero_http_bytes(self):
        for decision in (False,1):
            with self.subTest(decision=decision):
                p,port=self.child(status=297)
                s=self.setup_session(p,port)
                case=s.for_case(Q,MAN,PIN)
                called=[]
                grant=permit(decision=decision,trace=called)
                with self.assertRaises(w.Refused): case.exchange(grant)
                self.assertEqual(called,["claim"])
                self.assertEqual(p.stdout.readline().strip(),"accepted; HTTP bytes at close: zero")
                self.assertIsNone(case.raw_request)
                self.assertIsNone(case.raw_envelope)
                self.assertIsNone(case.receipt)
                with self.assertRaises(w.Refused): case.exchange(grant)
                self.assertEqual(called,["claim"])

    def test_missing_last_send_permission_does_not_emit_request_or_fake_journal(self):
        p,port=self.child()
        s=self.setup_session(p,port)
        case=s.for_case(Q,MAN,PIN)
        with self.assertRaises(w.Refused): case.exchange(REQ)
        from select import select
        self.assertEqual(select([p.stdout],[],[],.05)[0],[])
        self.assertIsNone(case.raw_request)
        self.assertIsNone(case.receipt)
