"""Independent comparison-vs-previous-authority checks on disposable fixtures.

Actual first-party TLS, SQLite, local coordinator HTTPS and explicit old grants.
No external connector/network, real device, or model.
"""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import os
import shutil
import ssl
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from server import Workbench
from literal_fields import requested
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host, _attachment_batch_preflight
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_ROUTE as AB, ATTACHMENT_BOOTSTRAP_HEADER as ABH,
    ATTACHMENT_UPLOAD_ROUTE as AU, ATTACHMENT_UPLOAD_HEADER as AUH,
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE as RB, ATTACHMENT_RESULT_BOOTSTRAP_HEADER as RBH,
    ATTACHMENT_RESULT_READ_ROUTE as RR, ATTACHMENT_RESULT_READ_HEADER as RRH,
)
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, BOOTSTRAP_HEADER, BROWSER_CSRF_HEADER
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_first_party_host import HISTORY_BOOTSTRAP_ROUTE as HB, HISTORY_READ_ROUTE as HR
from mobile_backend_local import bind_local_status_backend
from mobile_source_preview import LocalMobileSourcePreview
import test_mobile_first_party_history_host as direct
import test_mobile_history_read_contract as history_fixture
from test_mobile_history_read_contract import BOOT_H, READ_H
import test_mobile_coordinator_service as relay_fixture
from test_attachment_typed_field import txt, src, book_xml, cols, typed_row

EF,ENTITY,TF,VALUE="柜位编号","Kestrel-16","盘存量","17"
QUESTION=f"逐份比较这2份附件中「{EF}」为「{ENTITY}」的「{TF}」原文字面及原始类型"
T=txt(f"{EF}\t{TF}\n{ENTITY}\t{VALUE}\nCrow-22\t{VALUE}",name="同名盘存.txt")
B=src("同名账本.xlsx",book_xml(cols(1,EF,TF)+typed_row(11,ENTITY,"n",VALUE)+typed_row(17,"Crow-22","n",VALUE))[1])
ROWS=(T,B)
DENIED=(403,{"status":"denied"},None)
PICK={"format":"xlsx","region":"项目","row":11,"entity_field":EF,"entity":ENTITY,"target_field":TF,"cell_type":"number"}


def new_compare(wb,thread):
    rid=uuid4().hex
    code,reg=wb.new_chat_batch(thread,{"request_id":rid,"instruction":QUESTION,"expected":2,
                                      "files":[{"filename":n,"sha256":d} for n,_,d in ROWS]})
    if code!=201:raise AssertionError("new synthetic comparison must be independently registered")
    return rid,reg["batch_id"]


def put_compare(wb,rid,task):
    for i,(n,b,_) in enumerate(ROWS):
        wb.upload(task,{"filename":n,"event_id":f"{rid}:{i}","data":b64encode(b).decode("ascii")})


def settled(case,wb,task):
    until=monotonic()+5
    while monotonic()<until:
        state=wb.status(task)
        if state["state"] in ("complete","failed"):
            case.assertEqual(state["state"],"complete",state)
            return state
        sleep(.015)
    case.fail("synthetic comparison did not settle")


@skipUnless(direct.OPENSSL,"OpenSSL required for actual disposable loopback TLS")
class CompareDirectAuthority(TestCase):
    setUp=direct.NativeHistoryHostTest.setUp
    post=direct.NativeHistoryHostTest.post
    pair=direct.NativeHistoryHostTest.pair
    share_history=history_fixture.MobileHistoryReadContract.share

    def boot(self,host,cookie):
        return self.post(host,HB,{},cookie=cookie,extra={BOOT_H:"v1"})
    def read(self,host,cookie,approval,body=None):
        return self.post(host,HR,{} if body is None else body,cookie=cookie,extra={READ_H:approval["history_proof"]})

    def test_old_literal_upload_result_history_proofs_never_read_or_upload_compare(self):
        provider=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        local_provider=self.enterContext(patch.object(LoopbackMobileTextProvider,"_request",side_effect=AssertionError("no phone model")))
        transport=self.enterContext(patch("attachment_model_transport.PreparedRequest.send",side_effect=AssertionError("no egress")))
        self.assertIsNone(requested(QUESTION))
        self.app.begin_turn(self.thread,str(uuid4()),"合成普通历史见证",_fixed_offline=True)
        wb=self.workbench
        old=wb.new({"instruction":"查原文字段：柜位编号","expected":1})["batch_id"]
        wb.link_chat_task(self.thread,{"task_id":old})
        rid,new=new_compare(wb,self.thread)
        self.assertFalse(_attachment_batch_preflight(wb,self.thread,LoopbackAttachmentBatch(new,2)))
        with open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=wb,thread_id=self.thread,
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda p:True,
                local_model=LoopbackMobileTextProvider("unused",1,enabled=True),
                loopback_attachment_batch=LoopbackAttachmentBatch(old,1),confirm_loopback_attachments=True,
                enable_history_view=True) as host:
            phone,cookie=self.pair(host) # status + separate one-message model permission, no send
            self.assertTrue(host._workspace.replace_status_scope(phone.device_id,thread_ids=frozenset({self.thread}),
                                                                 task_ids=frozenset({old,new}),confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone,self.thread,confirmed=True).state,"allowed")
            owner=host.attachment_controls
            self.assertTrue(owner.grant(phone,confirmed=True))
            code,up,_=self.post(host,AB,{},cookie=cookie,extra={ABH:"v1"})
            self.assertEqual(code,200)
            # The still collecting ordinary comparison cannot acquire the
            # exact phone upload grant even with native explicit intent.
            self.assertIsNone(owner._admission.grant(phone,thread_id=self.thread,task_id=new,expected=2,confirmed=True))
            # Old proof cannot select a comparison task in the upload envelope.
            body={"event_id":str(uuid4()),"filename":T[0],"data":b64encode(T[1]).decode("ascii"),"task_id":new}
            self.assertEqual(self.post(host,AU,body,cookie=cookie,extra={AUH:up["upload_proof"]}),DENIED)
            self.assertEqual(wb.status(new)["ready"],0)
            # Positive old-authority control: same filename only, a previously
            # approved fixed literal task; deliberately unrelated raw value.
            body={"event_id":str(uuid4()),"filename":T[0],"data":b64encode("柜位编号：Old-8\n".encode()).decode("ascii")}
            code,ack,_=self.post(host,AU,body,cookie=cookie,extra={AUH:up["upload_proof"]})
            self.assertEqual((code,ack["received"]),(200,1))
            old_state=settled(self,wb,old)
            self.assertTrue(owner.grant_result(phone,confirmed=True))
            code,old_result,_=self.post(host,RB,{},cookie=cookie,extra={RBH:"v1"})
            self.assertEqual(code,200)
            code,view,_=self.post(host,RR,{},cookie=cookie,extra={RRH:old_result["result_proof"]})
            self.assertEqual(code,200)
            self.assertEqual([v["value"] for v in view["fields"]],["Old-8"])
            history=self.share_history(host,phone,cookie)
            code,chat,_=self.post(host,BOOTSTRAP_ROUTE,{},cookie=cookie,extra={BOOTSTRAP_HEADER:"v1"})
            self.assertEqual(code,200)
            # Only ordinary owner submits the comparison originals.
            put_compare(wb,rid,new);state=settled(self,wb,new)
            self.assertIn("已逐份比较原文关系",state["result"]["text"])
            self.assertIn(VALUE,state["result"]["text"])
            backend=bind_local_status_backend(workspace_scope=host._workspace._sessions._scope,
                                               assistant=self.app,workbench=wb)
            self.assertIsNone(backend.task(host._workspace._sessions._scope,new))
            self.assertFalse(owner._admission.grant_result(phone,thread_id=self.thread,task_id=new,expected=2,confirmed=True))
            for proof in ({AUH:up["upload_proof"]},{RRH:old_result["result_proof"]},
                          {READ_H:history["history_proof"]},{BROWSER_CSRF_HEADER:chat["reply_csrf"]}):
                for path in (f"/api/tasks/{new}/sources/1/relation-compare",f"/api/tasks/{new}/sources/1/relation",
                             f"/api/tasks/{new}/result.md"):
                    self.assertEqual(self.post(host,path,PICK,cookie=cookie,extra=proof),DENIED)
            self.assertEqual(self.post(host,RR,{"task_id":new},cookie=cookie,extra={RRH:old_result["result_proof"]}),DENIED)
            self.assertEqual(self.post(host,HR,{"task_id":new},cookie=cookie,extra={READ_H:history["history_proof"]}),DENIED)
            code,hist,_=self.read(host,cookie,history)
            self.assertEqual(code,200)
            text=json.dumps(hist,ensure_ascii=False)
            self.assertIn("合成普通历史见证",text)
            self.assertNotIn(QUESTION,text);self.assertNotIn(ENTITY,text)
            code,still_old,_=self.post(host,RR,{},cookie=cookie,extra={RRH:old_result["result_proof"]})
            self.assertEqual((code,still_old),(200,view))
            # A still-live same-device old proof cannot be used at its exact
            # deadline; neither expiry nor repeated reads turn into SEND.
            self.enterContext(patch.object(host._workspace._sessions,"_now",
                                         return_value=max(old_result["expires_at"],up["expires_at"])))
            self.assertEqual(self.post(host,RR,{},cookie=cookie,extra={RRH:old_result["result_proof"]}),DENIED)
            self.assertEqual(self.post(host,AU,body,cookie=cookie,extra={AUH:up["upload_proof"]}),DENIED)
            self.assertEqual(self.post(host,f"/api/tasks/{new}/sources/1/relation-compare",PICK,cookie=cookie,
                                       extra={RRH:old_result["result_proof"]}),DENIED)
        self.assertEqual(wb.status(new),state);self.assertEqual(wb.status(old),old_state)
        provider.assert_not_called();local_provider.assert_not_called();transport.assert_not_called()


@skipUnless(os.name=="posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
            "private disposable POSIX TLS coordinator fixture required")
class CompareRelayAuthority(TestCase):
    setUpClass=classmethod(relay_fixture.RealLoopbackCoordinator.setUpClass.__func__)
    setUp=relay_fixture.RealLoopbackCoordinator.setUp
    desktop=relay_fixture.RealLoopbackCoordinator.desktop
    pair_phone=relay_fixture.RealLoopbackCoordinator.pair_phone
    approve=relay_fixture.RealLoopbackCoordinator.approve

    def test_relay_chat_grant_cannot_acquire_comparison_source_or_history(self):
        provider=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        local_provider=self.enterContext(patch.object(LoopbackMobileTextProvider,"_request",side_effect=AssertionError("no model")))
        root=Path(self.enterContext(TemporaryDirectory()))
        app=self.enterContext(closing(AssistantStore(root/"ordinary.sqlite")))
        wb=self.enterContext(closing(Workbench(root/"ordinary.sqlite")))
        self.thread=app.new_thread("同名合成中继会话")["id"]
        rid,new=new_compare(wb,self.thread);put_compare(wb,rid,new)
        state=settled(self,wb,new)
        self.assertIn("已逐份比较原文关系",state["result"]["text"])
        post,cookie=self.pair_phone()
        self.assertTrue(self.approve())
        self.assertIsNone(self.transport.poll_verified(self.route))
        code,boot,_=post(BOOTSTRAP_ROUTE,{},cookie=cookie)
        self.assertEqual(code,200)
        for proof in (boot["send_csrf"],boot["reply_csrf"],boot["ack_csrf"]):
            for route,payload in ((f"/api/tasks/{new}/sources/1/relation-compare",PICK),
                                  (f"/api/tasks/{new}/sources/1/relation",PICK),
                                  (f"/api/tasks/{new}/result.md",{}),(AB,{}),(RR,{}),(HB,{}),(HR,{})):
                self.assertEqual(post(route,payload,cookie=cookie,proof=proof),DENIED)
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.assertEqual(app.history(self.thread),[])
        self.assertEqual(wb.status(new),state)
        provider.assert_not_called();local_provider.assert_not_called()


class CompareOldSourceAndConnector(TestCase):
    def test_same_bytes_in_old_text_grant_do_not_transfer_source_or_connector_authority(self):
        from feishu_intake import FeishuIntake
        from test_feishu_bridge import ROUTE,message
        from mobile_sessions import MobileSessionStore
        from mobile_grants import MobileGrantStore
        from server import Problem
        provider=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        transport=self.enterContext(patch("attachment_model_transport.PreparedRequest.send",side_effect=AssertionError("no egress")))
        root=Path(self.enterContext(TemporaryDirectory()))
        db=root/"app.sqlite"
        app=self.enterContext(closing(AssistantStore(db)))
        wb=self.enterContext(closing(Workbench(db,model="never-used",model_port=1)))
        thread=app.new_thread("同名普通原件")["id"]
        old=wb.new({"instruction":"旧原件保留","expected":1})["batch_id"]
        wb.link_chat_task(thread,{"task_id":old})
        wb.upload(old,{"event_id":uuid4().hex,"filename":T[0],"data":b64encode(T[1]).decode("ascii")})
        settled(self,wb,old)
        rid,new=new_compare(wb,thread);put_compare(wb,rid,new)
        expected=settled(self,wb,new)
        self.assertIn("已逐份比较原文关系",expected["result"]["text"])
        sessions=MobileSessionStore(root/"phone.sqlite","fresh")
        grants=MobileGrantStore(sessions)
        lane=LocalMobileSourcePreview(grants,assistant=app,workbench=wb)
        pending=sessions.claim_invite(sessions.new_invite())
        self.assertTrue(sessions.approve_pair(sessions.pending_pair().pair_id,pending.comparison_code))
        phone=sessions.redeem_claim(pending.claim_secret)
        self.assertTrue(grants.replace(phone.device_id,task_ids=frozenset({old,new})))
        digest=sha256(T[1]).hexdigest()
        self.assertTrue(lane.approve(phone.device_id,old,0,digest,confirmed=True))
        self.assertEqual(lane.preview(phone.session_secret,old,0,trusted_origin=True),{"text":T[1].decode()})
        # The exact same first TXT filename AND bytes appear in the new
        # comparison; the distinct source task remains denied before BLOB read.
        with patch.object(wb,"preview_source",side_effect=AssertionError("new compare source must never load")) as read:
            self.assertFalse(lane.approve(phone.device_id,new,0,digest,confirmed=True))
            self.assertIsNone(lane.preview(phone.session_secret,new,0,trusted_origin=True))
            read.assert_not_called()
        self.assertTrue(grants.replace(phone.device_id,task_ids=frozenset({old,new})))
        self.assertIsNone(lane.preview(phone.session_secret,old,0,trusted_origin=True))
        self.assertIsNone(lane.preview(phone.session_secret,new,0,trusted_origin=True))
        self.assertTrue(lane.approve(phone.device_id,old,0,digest,confirmed=True))
        self.assertEqual(lane.preview(phone.session_secret,old,0,trusted_origin=True),{"text":T[1].decode()})
        self.assertFalse(lane.approve(phone.device_id,new,0,digest,confirmed=True))
        with FeishuIntake(db,ROUTE,lambda resource,limit:T[1]) as intake:
            msg=message(0,count=2)
            msg["event"]["message"]["content"]=json.dumps({"text":"/collect 2 "+QUESTION})
            linked=intake.submit_authenticated(msg)["batch_id"]
            for n in (1,2):intake.submit_authenticated(message(n,anchor=0))
            with patch.object(wb.core,"read_bytes",side_effect=AssertionError("relation comparison cannot use connector bytes")) as read:
                self.assertEqual(wb.register_feishu_jobs(intake),[linked])
                until=monotonic()+5
                while monotonic()<until:
                    rejected=wb.status(linked)
                    if rejected["state"] in ("complete","failed"):break
                    sleep(.015)
                self.assertEqual((rejected["source"],rejected["state"],rejected["result"]),("feishu","failed",None))
                read.assert_not_called()
            with self.assertRaises(Problem) as exc:
                wb.verify_desktop_relation(linked,0,{**PICK,"format":"txt","region":None,"row":2,"cell_type":"text"},comparison=True)
            self.assertEqual(exc.exception.status,409)
        self.assertEqual(wb.status(new),expected)
        provider.assert_not_called();transport.assert_not_called()
