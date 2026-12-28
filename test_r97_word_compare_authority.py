"""New Word+TXT compare has no XLSX; verify legacy phone-source fence."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic,sleep
from unittest import TestCase,skipUnless
from unittest.mock import patch
from uuid import uuid4

from assistant_store import AssistantStore
from mobile_backend_local import bind_local_status_backend
from mobile_source_preview import LocalMobileSourcePreview
from mobile_sessions import MobileSessionStore
from mobile_grants import MobileGrantStore
from openqa_publication import withhold_attachment_draft
from server import Workbench,Problem
from test_word_table_offline_field import DOCX_AVAILABLE,stock_table
from test_attachment_typed_field import src,txt

EF,ENTITY,TF,VALUE="箱架标记","Sparrow-F9","冷藏格","Cedar-83"
Q=f"逐份比较这2份附件中「{EF}」为「{ENTITY}」的「{TF}」原文字面及原始类型"
T=txt(f"{EF}\t{TF}\n{ENTITY}\t{VALUE}\nOriole-U3\tSpare-72",name="同名冷藏.txt")

@skipUnless(DOCX_AVAILABLE,"pinned actual python-docx writer required for Word comparison")
class WordCompareAuthority(TestCase):
    def setUp(self):
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.transport=self.enterContext(patch("attachment_model_transport.PreparedRequest.send",side_effect=AssertionError("no model transport")))
        d=Path(self.enterContext(TemporaryDirectory()))
        self.path=d/"app.sqlite"
        self.app=self.enterContext(closing(AssistantStore(self.path)))
        self.wb=self.enterContext(closing(Workbench(self.path,model="never-used",model_port=1)))
        self.thread=self.app.new_thread("合成原文核对")["id"]
        self.doc=src("同名冷藏.docx",stock_table(((EF,TF),("Dove-X6","Other-21")),
                                                   ((EF,TF),("Crow-C2",VALUE),(ENTITY,VALUE))))
        self.old=self.wb.new({"instruction":"留存本机旧文档","expected":1})["batch_id"]
        self.wb.link_chat_task(self.thread,{"task_id":self.old})
        self.wb.upload(self.old,{"event_id":uuid4().hex,"filename":T[0],"data":b64encode(T[1]).decode("ascii")})
        old_state=self.settle(self.old)
        self.assertEqual(old_state["result"]["mode"],"attachment-withheld")
        rid=uuid4().hex
        self.manifest=[{"filename":n,"sha256":h} for n,_,h in (T,self.doc)]
        code,reg=self.wb.new_chat_batch(self.thread,{"request_id":rid,"instruction":Q,"expected":2,
                                                   "files":self.manifest})
        self.assertEqual(code,201);self.new=reg["batch_id"]
        for i,(n,raw,h) in enumerate((T,self.doc)):
            self.wb.upload(self.new,{"event_id":f"{rid}:{i}","filename":n,"data":b64encode(raw).decode("ascii")})
        self.result=self.settle(self.new)
        self.assertIn("已逐份比较原文关系",self.result["result"]["text"])
        picked=self.wb.verify_desktop_relation(self.new,1,{"format":"docx","region":2,"row":3,
                        "entity_field":EF,"entity":ENTITY,"target_field":TF,"cell_type":"text"},comparison=True)
        self.assertEqual((picked["value"],picked["value_anchor"]),(VALUE,{"format":"docx","region":2,"row":3,"column":2}))
        self.sessions=MobileSessionStore(d/"phone.sqlite","scope")
        self.grants=MobileGrantStore(self.sessions)
        self.lane=LocalMobileSourcePreview(self.grants,assistant=self.app,workbench=self.wb)
        claim=self.sessions.claim_invite(self.sessions.new_invite())
        self.assertTrue(self.sessions.approve_pair(self.sessions.pending_pair().pair_id,claim.comparison_code))
        self.phone=self.sessions.redeem_claim(claim.claim_secret)
        self.assertTrue(self.grants.replace(self.phone.device_id,task_ids=frozenset({self.old,self.new})))
        # Unlike XLSX, the old status projection may show counts for this
        # Word+TXT task; never assume its exclusion protects the raw source.
        backend=bind_local_status_backend(workspace_scope="scope",assistant=self.app,workbench=self.wb)
        self.assertEqual(backend.task("scope",self.new)["batch_id"],self.new)
        self.digest=sha256(T[1]).hexdigest()
        self.assertTrue(self.lane.approve(self.phone.device_id,self.old,0,self.digest,confirmed=True))
        self.assertEqual(self.lane.preview(self.phone.session_secret,self.old,0,trusted_origin=True),{"text":T[1].decode()})

    def settle(self,task):
        end=monotonic()+5
        while monotonic()<end:
            state=self.wb.status(task)
            if state["state"] in ("complete","failed"):
                self.assertEqual(state["state"],"complete",state)
                return state
            sleep(.015)
        self.fail("synthetic task did not settle")

    def deny_new(self):
        # The raw BLOB reader must not be run just to decide mobile consent.
        with patch("attachment_model_owner._registered_originals",side_effect=AssertionError("mobile must not inspect complete relation")) as read:
            self.assertFalse(self.lane.approve(self.phone.device_id,self.new,0,self.digest,confirmed=True),
                             "desktop-only exact comparison must never gain legacy mobile raw source consent")
            self.assertIsNone(self.lane.preview(self.phone.session_secret,self.new,0,trusted_origin=True))
            with self.assertRaises(Problem) as exc:
                self.wb.preview_source(self.new,0)
            self.assertEqual(exc.exception.status,403)
            read.assert_not_called()
        self.assertEqual(self.lane.preview(self.phone.session_secret,self.old,0,trusted_origin=True),
                         {"text":T[1].decode()})
        self.model.assert_not_called();self.transport.assert_not_called()

    def test_word_txt_status_and_old_same_txt_authority_do_not_enable_compare_source(self):
        self.deny_new()

    def test_value_free_legacy_receipt_cannot_enable_mobile_source_for_exact_word_compare(self):
        # Synthetic partial rollback/corrupted result: preserve the exact
        # registered comparison question, original manifest and file bytes,
        # but replace its result with the canonical old value-free receipt.
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE workbench_tasks SET result=? WHERE id=?",
                       (json.dumps(withhold_attachment_draft(self.manifest)),self.new))
        canonical=withhold_attachment_draft(self.manifest)
        restored=self.wb.status(self.new)
        self.assertEqual((restored["state"],restored["result"]),("complete",canonical))
        self.assertNotIn(VALUE,self.wb.export_result(self.new).decode("utf-8"))
        self.deny_new()
