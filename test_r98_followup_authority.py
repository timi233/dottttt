"""Independent new same-batch comparison followup boundary on actual synthetic TLS.
No real phone, LAN, model, external connector, or user originals.
"""
from base64 import b64encode
from contextlib import closing
import json
from pathlib import Path
import os
import shutil
import ssl
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from server import Workbench
from mobile_backend_local import bind_local_status_backend
from mobile_first_party_host import LoopbackAttachmentBatch, open_first_party_mobile_host
from mobile_first_party_attachment_protocol import (
    ATTACHMENT_BOOTSTRAP_ROUTE as AB, ATTACHMENT_BOOTSTRAP_HEADER as ABH,
    ATTACHMENT_UPLOAD_ROUTE as AU, ATTACHMENT_UPLOAD_HEADER as AUH,
    ATTACHMENT_RESULT_BOOTSTRAP_ROUTE as RB, ATTACHMENT_RESULT_BOOTSTRAP_HEADER as RBH,
    ATTACHMENT_RESULT_READ_ROUTE as RR, ATTACHMENT_RESULT_READ_HEADER as RRH,
)
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, BOOTSTRAP_HEADER, BROWSER_CSRF_HEADER
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_history_read_contract import BOOT_H, READ_H
import test_r96_compare_authority as previous
import test_mobile_first_party_history_host as direct
import test_mobile_coordinator_service as relay
from test_word_table_offline_field import DOCX_AVAILABLE, stock_table
from test_attachment_typed_field import src, txt, book_xml, cols

EF,OLD,NEW,TF="箱架标记","Tern-N4","Wren-G7","封存位置"
FIRST,SECOND,THIRD="Birch-A5","Cedar-U9","Pine-Z6"
def question(entity):
    return f"逐份比较这2份附件中「{EF}」为「{entity}」的「{TF}」原文字面及原始类型"

def new_followup(case,wb,thread,*,word=True):
    t=txt(f"{EF}\t{TF}\n{OLD}\t{FIRST}\n{NEW}\t{SECOND}",name="同名封存.txt")
    d=(src("同名封存.docx",stock_table(((EF,TF),(OLD,FIRST),(NEW,THIRD)))) if word
       else book_xml(cols(1,EF,TF)+cols(2,OLD,FIRST)+cols(3,NEW,THIRD)))
    rows=(t,d)
    manifest=[{"filename":n,"sha256":h} for n,_,h in rows]
    rid=uuid4().hex
    code,reg=wb.new_chat_batch(thread,{"request_id":rid,"instruction":question(OLD),
                                     "expected":2,"files":manifest})
    case.assertEqual(code,201);task=reg["batch_id"]
    for i,(name,raw,_) in enumerate(rows):
        wb.upload(task,{"event_id":f"{rid}:{i}","filename":name,"data":b64encode(raw).decode("ascii")})
    before=previous.settled(case,wb,task)
    case.assertIn(FIRST,before["result"]["text"])
    case.assertNotIn(SECOND,before["result"]["text"])
    case.assertNotIn(THIRD,before["result"]["text"])
    source=wb.verify_desktop_relation(task,0,{"format":"txt","region":None,"row":2,"entity_field":EF,
        "entity":OLD,"target_field":TF,"cell_type":"text"},comparison=True)
    # The exact same payload is genuinely valid on the local ordinary
    # Workbench with a service epoch. It is *not* a capability on a phone.
    epoch=uuid4().hex
    payload={"epoch":epoch,"source_scope_sha256":source["scope_sha256"],
             "instruction":question(NEW),"files":manifest}
    opened=wb.relation_followup(thread,task,payload,service_epoch=epoch)
    case.assertEqual(opened["kind"],"relation-followup")
    case.assertEqual([s["value"] for s in opened["sources"]],[SECOND,THIRD])
    case.assertEqual(wb.status(task),before)
    return task,before,payload,f"/api/assistant/threads/{thread}/tasks/{task}/relation-followup"


@skipUnless(direct.OPENSSL and DOCX_AVAILABLE,"disposable TLS and pinned actual Word writer required")
class FollowupDirectAuthority(TestCase):
    setUp=direct.NativeHistoryHostTest.setUp
    post=direct.NativeHistoryHostTest.post
    pair=direct.NativeHistoryHostTest.pair
    share_history=previous.CompareDirectAuthority.share_history
    boot=previous.CompareDirectAuthority.boot
    read=previous.CompareDirectAuthority.read

    def test_old_mobile_proofs_cannot_open_same_thread_relation_followup(self):
        provider=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        local=self.enterContext(patch.object(LoopbackMobileTextProvider,"_request",side_effect=AssertionError("no model")))
        transport=self.enterContext(patch("attachment_model_transport.PreparedRequest.send",side_effect=AssertionError("no egress")))
        self.app.begin_turn(self.thread,str(uuid4()),"允许的普通合成历史",_fixed_offline=True)
        wb=self.workbench
        old=wb.new({"instruction":"查原文字段：箱架标记","expected":1})["batch_id"]
        wb.link_chat_task(self.thread,{"task_id":old})
        task,before,payload,path=new_followup(self,wb,self.thread)
        with open_first_party_mobile_host(enabled=True,assistant=self.app,workbench=wb,thread_id=self.thread,
                cert_file=self.cert,key_file=self.key,verify_private_directory=lambda p:True,
                local_model=LoopbackMobileTextProvider("unused",1,enabled=True),
                loopback_attachment_batch=LoopbackAttachmentBatch(old,1),confirm_loopback_attachments=True,
                enable_history_view=True) as host:
            phone,cookie=self.pair(host)
            self.assertTrue(host._workspace.replace_status_scope(phone.device_id,thread_ids=frozenset({self.thread}),
                                                                task_ids=frozenset({old,task}),confirmed=True))
            # Word+TXT may project counts; this is precisely why status
            # assistance is not equivalent to the new ordinary result route.
            backend=bind_local_status_backend(workspace_scope=host._workspace._sessions._scope,
                                               assistant=self.app,workbench=wb)
            counts=backend.task(host._workspace._sessions._scope,task)
            self.assertEqual(counts["batch_id"],task)
            self.assertNotIn(SECOND,json.dumps(counts,ensure_ascii=False))
            self.assertTrue(host.owner_controls.allow(phone,self.thread,confirmed=True).state=="allowed")
            owner=host.attachment_controls
            self.assertTrue(owner.grant(phone,confirmed=True))
            code,up,_=self.post(host,AB,{},cookie=cookie,extra={ABH:"v1"})
            self.assertEqual(code,200)
            upload={"event_id":str(uuid4()),"filename":"同名封存.txt",
                    "data":b64encode("箱架标记：旧授权值\n".encode()).decode("ascii")}
            code,_,_=self.post(host,AU,upload,cookie=cookie,extra={AUH:up["upload_proof"]})
            self.assertEqual(code,200);old_before=previous.settled(self,wb,old)
            self.assertTrue(owner.grant_result(phone,confirmed=True))
            code,result,_=self.post(host,RB,{},cookie=cookie,extra={RBH:"v1"})
            self.assertEqual(code,200)
            code,old_view,_=self.post(host,RR,{},cookie=cookie,extra={RRH:result["result_proof"]})
            self.assertEqual(code,200)
            self.assertEqual([f["value"] for f in old_view["fields"]],["旧授权值"])
            history=self.share_history(host,phone,cookie)
            code,chat,_=self.post(host,BOOTSTRAP_ROUTE,{},cookie=cookie,extra={BOOTSTRAP_HEADER:"v1"})
            self.assertEqual(code,200)
            with patch.object(wb,"relation_followup",side_effect=AssertionError("no phone original read")) as access:
                for proof in ({},
                              {AUH:up["upload_proof"]},
                              {RRH:result["result_proof"]},
                              {READ_H:history["history_proof"]},
                              {BROWSER_CSRF_HEADER:chat["send_csrf"]},
                              {BROWSER_CSRF_HEADER:chat["reply_csrf"]}):
                    self.assertEqual(self.post(host,path,payload,cookie=cookie,extra=proof),
                                     (403,{"status":"denied"},None))
                access.assert_not_called()
            # Valid old same-thread proofs still select only authorized
            # original old content and history, never the transient followup.
            code,old_again,_=self.post(host,RR,{},cookie=cookie,extra={RRH:result["result_proof"]})
            self.assertEqual((code,old_again),(200,old_view))
            code,hist,_=self.read(host,cookie,history)
            self.assertEqual(code,200)
            raw=json.dumps(hist,ensure_ascii=False)
            self.assertIn("允许的普通合成历史",raw)
            for value in (NEW,SECOND,THIRD,question(NEW)):
                self.assertNotIn(value,raw)
        self.assertEqual(wb.status(task),before);self.assertEqual(wb.status(old),old_before)
        provider.assert_not_called();local.assert_not_called();transport.assert_not_called()


@skipUnless(os.name=="posix" and ssl.HAS_TLSv1_3 and shutil.which("openssl"),
            "disposable POSIX coordinator TLS required")
class FollowupRelayAuthority(TestCase):
    setUpClass=classmethod(relay.RealLoopbackCoordinator.setUpClass.__func__)
    setUp=relay.RealLoopbackCoordinator.setUp
    desktop=relay.RealLoopbackCoordinator.desktop
    pair_phone=relay.RealLoopbackCoordinator.pair_phone
    approve=relay.RealLoopbackCoordinator.approve

    def test_existing_same_thread_relay_proofs_deny_new_exact_followup_route(self):
        provider=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        local=self.enterContext(patch.object(LoopbackMobileTextProvider,"_request",side_effect=AssertionError("no model")))
        root=Path(self.enterContext(TemporaryDirectory()))
        app=self.enterContext(closing(AssistantStore(root/"ordinary.sqlite")))
        wb=self.enterContext(closing(Workbench(root/"ordinary.sqlite")))
        # The active relay scope is the exact same ordinary conversation id.
        # pair_phone generates a new route from this self.thread, not the
        # initial disposable fixture route.
        self.thread=app.new_thread("合成同会话续问")["id"]
        task,before,payload,path=new_followup(self,wb,self.thread,word=False)
        post,cookie=self.pair_phone()
        self.assertEqual(self.route.thread_id,self.thread)
        self.assertTrue(self.approve())
        self.assertIsNone(self.transport.poll_verified(self.route))
        code,boot,_=post(BOOTSTRAP_ROUTE,{},cookie=cookie)
        self.assertEqual(code,200)
        with patch.object(wb,"relation_followup",side_effect=AssertionError("no remote original read")) as access:
            for proof in (None,boot["send_csrf"],boot["reply_csrf"],boot["ack_csrf"]):
                self.assertEqual(post(path,payload,cookie=cookie,proof=proof),(403,{"status":"denied"},None))
            access.assert_not_called()
        self.assertIsNone(self.transport.poll_verified(self.route))
        self.assertEqual(app.history(self.thread),[])
        self.assertEqual(wb.status(task),before)
        provider.assert_not_called();local.assert_not_called()
