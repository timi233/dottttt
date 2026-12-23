"""Ordinary Workbench registration/ingest/completion; no model, external I/O or customer data."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
import tempfile
from threading import Event
from time import monotonic,sleep
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import attachment_model_owner as owners
from assistant_store import AssistantStore
from server import Workbench

QUESTION = "这三份附件的负责人是谁？"
DOCS = (("记录.txt","负责人：雪松".encode()), ("记录.txt","负责人：蓝杉".encode()),
        ("第三份.txt","负责人：白桦".encode()))
def hash_(raw):
    return sha256(raw).hexdigest()


@dataclass(frozen=True)
class Intent:
    model: str
    port: int
    question_sha256: str
    sources: tuple
    request_sha256: str
    grammar: bool


@dataclass(frozen=True)
class Request:
    intent: Intent


def build(review, question, docs):
    # Synthetic transport boundary. Never opens a model port.
    return Request(Intent(review.model, review.port, hash_(question.encode()),
                          tuple((n,len(b),d) for n,b,d in docs), hash_(b"test-body"), review.grammar))


class OwnerTests(unittest.TestCase):
    def setUp(self):
        path = self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "fresh.sqlite"
        self.model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        self.store = self.enterContext(closing(AssistantStore(str(path))))
        self.wb = Workbench(path)
        self.addCleanup(lambda: self.wb.close())
        self.thread = self.store.new_thread("同名会话")["id"]
        self.task = self.batch(self.thread)
        self.s = owners.DesktopSelection(self.thread,self.task,1,"fixture/model",11434,"upload-1")
        self.o = owners.AttachmentModelOwner(self.wb,lambda: self.s)

    def batch(self, thread, docs=DOCS):
        req = uuid4().hex
        code, row = self.wb.new_chat_batch(thread, {"request_id":req, "instruction":QUESTION if len(docs)==3 else "这些附件的负责人是谁？", "expected":len(docs),
                            "files":[{"filename":n, "sha256":hash_(b)} for n,b in docs]})
        self.assertEqual(code,201)
        t = row["batch_id"]
        for i,(name,raw) in enumerate(docs):
            self.wb.upload(t, {"event_id":f"{req}:{i}", "filename":name, "data":b64encode(raw).decode()})
        deadline = monotonic()+5
        while self.wb.status(t)["state"] != "complete":
            self.assertLess(monotonic(),deadline)
            sleep(.008)
        return t

    def grant(self, owner=None):
        o = owner or self.o
        r = o.begin()
        self.assertIsNotNone(r)
        p = o.allow(r, confirmed=True)
        self.assertIsNotNone(p)
        return r,p

    def prepared(self, owner=None):
        o = owner or self.o
        r,p = self.grant(o)
        proof = o.prepare(p, build)
        self.assertIsNotNone(proof)
        return r,p,proof

    def test_workbook_field_offer_stays_registered_complete_and_scoped(self):
        from evidence.office.docx_fixture import document
        from test_attachment_typed_field import book, cols
        first = book(cols(3,"Station","Holly 37"))[1]
        second = book(cols(4,"Station","Holly 37"))[1]
        books = (("同名.xlsx",first),("同名.xlsx",second))
        target = self.batch(self.thread,books)
        prior = self.store.new_thread("另一个同名会话")["id"]
        single = self.batch(self.thread,books[:1])
        words = self.batch(self.thread,(("同名.docx",document("字段：原值")),)*2)
        with patch.object(owners,"originals",side_effect=AssertionError("metadata only")):
            ok = owners.native_field_preview(self.wb,self.thread,target,7)
            self.assertEqual(ok.slots,tuple((n,hash_(raw)) for n,raw in books))
            # A single XLSX, repeated Word or TXT files retain their original
            # operations; this local button does not grant any new field read.
            for thread,t in ((prior,target),(self.thread,single),(self.thread,words),(self.thread,self.task)):
                with self.subTest(task=t), self.assertRaises(ValueError):
                    owners.native_field_preview(self.wb,thread,t,7)
            # Same names, values and byte budget do not replace the sealed order.
            with self.wb.lock:
                self.wb.db.execute("UPDATE workbench_chat_batch_requests SET manifest='[]' WHERE batch_id=?",(target,))
                self.wb.db.commit()
            with self.assertRaises(ValueError):
                owners.native_field_material(self.wb,ok)
        self.model.assert_not_called()

    def test_metadata_only_then_exact_one_read_each_side_of_claim(self):
        with patch.object(owners,"originals",wraps=owners.originals) as read:
            r = self.o.begin()
            self.assertEqual((r.question,r.sources,r.prior_status),
                             (QUESTION, tuple((n,len(b),hash_(b)) for n,b in DOCS),None))
            self.assertTrue(self.o.current(r))
            self.assertIsNone(self.o.allow(r))
            self.assertIsNone(self.o.allow(replace(r),confirmed=True))
            p = self.o.allow(r,confirmed=True)
            self.assertIsNone(self.o.allow(r,confirmed=True))
            self.assertIsNone(self.o.verify(p,build))
            self.assertFalse(self.o.finish(p,"deadline"))
            self.assertEqual(read.call_count,0)
            self.assertIsNone(self.wb.db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (owners._TABLE,)).fetchone())
            seen = []
            def builder(r,q,docs):
                seen.append((q,docs))
                return build(r,q,docs)
            proof = self.o.prepare(p,builder)
            triple = tuple((n,b,hash_(b)) for n,b in DOCS)
            self.assertEqual(seen,[(QUESTION,triple)])
            self.assertIsNone(self.o.prepare(p,builder))
            self.assertFalse(proof.claim_send(replace(proof.request.intent)))
            self.assertTrue(proof.claim_send(proof.request.intent))
            self.assertFalse(proof.claim_send(proof.request.intent))
            self.assertEqual(self.wb.db.in_transaction,False)
            self.assertEqual(read.call_count,1)
            self.assertEqual(self.o.verify(p,lambda rr,q,docs: (rr is r,q,docs)),(True,QUESTION,triple))
            self.assertIsNone(self.o.verify(p,build))
            self.assertEqual(read.call_count,2)
            self.assertFalse(self.o.finish(p,'private raw answer'))
            self.assertTrue(self.o.finish(p,'received'))
            self.assertFalse(self.o.finish(p,'deadline'))
            self.assertTrue(self.o.current(r))
            self.assertEqual(self.o.begin().prior_status,'received')
            self.assertIsNone(self.o.allow(self.o.begin(),confirmed=True))
            self.assertEqual(read.call_count,2)
            self.model.assert_not_called()

    def test_wrong_thread_unsupported_or_modified_metadata_no_source_read(self):
        other = self.store.new_thread("同名会话")["id"]
        base = self.s
        wrong_type = self.batch(self.thread,(("third.log",b"holder: aa"),)+DOCS[1:])
        with patch.object(owners,"originals",side_effect=AssertionError("no access")):
            for s in (None,replace(base,thread_id=other),replace(base,task_id=wrong_type),
                      replace(base,port=True), replace(base,model="https://not-an-endpoint"),
                      replace(base,grammar=1)):
                self.s=s
                self.assertIsNone(self.o.begin())
            self.s=base
            r,p=self.grant()
            with self.wb.lock:
                self.wb.db.execute("UPDATE workbench_chat_batch_requests SET manifest='[]' WHERE batch_id=?",(self.task,))
            self.assertFalse(self.o.current(r))
            self.assertIsNone(self.o.prepare(p,build))

    def test_changed_body_on_same_or_other_connection_stops_prepared_claim(self):
        for external in (False,True):
            with self.subTest(external=external):
                r,p,proof = self.prepared()
                with closing(sqlite3.connect(self.path)) as other:
                    db = other if external else self.wb.db
                    with self.wb.lock,db:
                        db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id LIKE '%:0'",
                                   (b"p"*len(DOCS[0][1]), self.task))
                self.assertFalse(proof.claim_send(proof.request.intent))
                self.assertIsNone(self.o.verify(p,build))
                with self.wb.lock:
                    self.wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id LIKE '%:0'",
                                       (DOCS[0][1], self.task))
                self.assertFalse(proof.claim_send(proof.request.intent))

    def test_switches_revoke_entry_and_in_flight_callbacks(self):
        r,p = self.grant()
        self.s=replace(self.s,selection_generation=2)
        self.assertIsNone(self.o.prepare(p,build))
        self.assertFalse(self.o.current(r))
        r,p = self.grant()
        entered,release=Event(),Event()
        def delay(rr,q,d):
            entered.set()
            self.assertTrue(release.wait(3))
            return build(rr,q,d)
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.o.prepare,p,delay)
            self.assertTrue(entered.wait(2))
            self.o.revoke(p)
            release.set()
            self.assertIsNone(future.result(timeout=3))
        r2,p2,proof=self.prepared()
        self.assertFalse(self.o.revoke(p))
        self.assertTrue(self.o.current(r2))
        self.s=replace(self.s,model_generation="upload-2")
        self.assertFalse(proof.claim_send(proof.request.intent))
        self.assertFalse(self.o.current(r2))

    def test_racing_two_owners_same_task_at_most_one_durable_commit(self):
        a,b = self.o,owners.AttachmentModelOwner(self.wb,lambda:self.s)
        first,second=self.prepared(a),self.prepared(b)
        def claim(entry):
            proof=entry[2]
            return proof.claim_send(proof.request.intent)
        with ThreadPoolExecutor(8) as pool:
            results=list(pool.map(claim, [first,second]*8))
        self.assertEqual(results.count(True),1)
        for o in (a,b):
            r=o.begin()
            self.assertEqual(r.prior_status,"attempted")
            self.assertIsNone(o.allow(r,confirmed=True))
        # The tombstone only stores immutable local registration and an enum.
        with closing(sqlite3.connect(self.path)) as db:
            [(task,rid,status)] = db.execute(f"SELECT * FROM {owners._TABLE}").fetchall()
            self.assertEqual((task,status),(self.task,"attempted"))
            self.assertRegex(rid,r"^[a-f0-9]{32}$")

    def test_close_during_verify_withholds_projection_but_can_finish_old_status(self):
        r,p,proof=self.prepared()
        self.assertTrue(proof.claim_send(proof.request.intent))
        started,release=Event(),Event()
        def projector(*_):
            started.set()
            self.assertTrue(release.wait(3))
            return "private rendering"
        with ThreadPoolExecutor(1) as pool:
            f=pool.submit(self.o.verify,p,projector)
            self.assertTrue(started.wait(2))
            self.o.close()
            release.set()
            self.assertIsNone(f.result(timeout=3))
        self.assertFalse(self.o.current(r))
        self.assertTrue(self.o.finish(p,"withheld"))
        self.assertIsNone(self.o.begin())

    def test_after_process_restart_and_config_change_old_task_never_resends(self):
        r,p,proof=self.prepared()
        self.assertTrue(proof.claim_send(proof.request.intent))
        self.o.close()
        self.wb.close()
        self.wb=Workbench(self.path)
        self.s=replace(self.s,port=41000,grammar=True,model_generation="new-service")
        new=owners.AttachmentModelOwner(self.wb,lambda:self.s)
        with patch.object(owners,"originals",side_effect=AssertionError("no read on reopen")):
            recovered=new.begin()
            self.assertEqual(recovered.prior_status,"attempted")
            self.assertIsNone(new.allow(recovered,confirmed=True))
            self.assertIsNone(new.prepare(p,build))
        self.s=replace(self.s,task_id=self.batch(self.thread),selection_generation=3)
        self.assertIsNone(new.begin().prior_status)

    def test_metadata_current_cannot_be_forged_and_bad_binds_never_send(self):
        r,p=self.grant()
        self.assertFalse(self.o.current(replace(r)))
        for key,value in (("question_sha256","a"*64),("sources",()),("port",43210),("grammar",True),("request_sha256","?")):
            with self.subTest(key=key):
                r,p=self.grant()
                def bad(r,q,docs):
                    return Request(replace(build(r,q,docs).intent,**{key:value}))
                self.assertIsNone(self.o.prepare(p,bad))
                self.assertIsNone(self.o.prepare(p,build))
                self.assertIsNone(self.o.verify(p,build))

    def test_foreign_writelock_never_held_across_network_or_long_ui_wait(self):
        r,p,proof=self.prepared()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            start=monotonic()
            self.assertFalse(proof.claim_send(proof.request.intent))
            self.assertLess(monotonic()-start,.75)
            db.rollback()
        self.assertEqual(self.wb.db.execute("PRAGMA busy_timeout").fetchone()[0],20000)
        self.assertTrue(proof.claim_send(proof.request.intent))
        self.assertTrue(self.o.finish(p,"deadline"))
        self.assertEqual(self.o.begin().prior_status,"deadline")

    def test_after_send_mismatching_raw_blocks_verifier_execution(self):
        r,p,proof=self.prepared()
        self.assertTrue(proof.claim_send(proof.request.intent))
        with self.wb.lock:
            self.wb.db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id LIKE '%:0'",
                               (b"p"*len(DOCS[0][1]), self.task))
        verifier=Mock(side_effect=AssertionError("never accept changed bytes"))
        self.assertIsNone(self.o.verify(p,verifier))
        verifier.assert_not_called()
        self.assertTrue(self.o.finish(p,"withheld"))

    def test_all_supported_counts_preserve_order_and_duplicate_names(self):
        for count in range(1,9):
            with self.subTest(count=count):
                docs = tuple(("同名.txt", f"slot {i}".encode()) for i in range(count))
                self.s = replace(self.s, task_id=self.batch(self.thread,docs), selection_generation=count+1)
                with patch.object(owners,"originals",wraps=owners.originals) as read:
                    r,p = self.grant()
                    self.assertEqual(read.call_count,0)
                    self.assertEqual(r.sources,tuple((n,len(b),hash_(b)) for n,b in docs))
                    expected = tuple((n,b,hash_(b)) for n,b in docs)
                    def builder(review,q,actual):
                        self.assertEqual(actual,expected)
                        return build(review,q,actual)
                    proof = self.o.prepare(p,builder)
                    self.assertTrue(proof.claim_send(proof.request.intent))
                    self.assertFalse(proof.claim_send(proof.request.intent))
                    self.assertEqual(self.o.verify(p,lambda r,q,actual:actual),expected)
                    self.assertEqual(read.call_count,2)
                    self.assertTrue(self.o.finish(p,"received"))
                    self.assertEqual(self.o.begin().prior_status,"received")
        self.model.assert_not_called()

    def test_duplicate_name_batch_never_uses_prefix_or_drifts_to_other_registration(self):
        docs = (("same.txt",b"one"),("same.txt",b"two"))
        mutations = ("inbox_count","registration_count","outbox_order","manifest_order","slot_order",
                     "missing_last","extra_slot","wrong_thread","phone_reservation","connector")
        for change in mutations:
            with self.subTest(change=change):
                task = self.batch(self.thread,docs)
                self.s = replace(self.s, task_id=task, selection_generation=self.s.selection_generation+1)
                r,p = self.grant()
                with self.wb.lock, self.wb.db as db:
                    rid = db.execute("SELECT request_id FROM workbench_chat_batch_requests WHERE batch_id=?",(task,)).fetchone()[0]
                    if change == "inbox_count":
                        db.execute("UPDATE batches SET expected=1 WHERE id=?",(task,))
                    elif change == "registration_count":
                        db.execute("UPDATE workbench_chat_batch_requests SET expected=1 WHERE batch_id=?",(task,))
                    elif change == "outbox_order":
                        receipt = json.loads(db.execute("SELECT payload FROM outbox WHERE batch_id=?",(task,)).fetchone()[0])
                        receipt["files"].reverse()
                        db.execute("UPDATE outbox SET payload=? WHERE batch_id=?",(json.dumps(receipt),task))
                    elif change == "manifest_order":
                        manifest = json.loads(db.execute("SELECT manifest FROM workbench_chat_batch_requests WHERE batch_id=?",(task,)).fetchone()[0])
                        db.execute("UPDATE workbench_chat_batch_requests SET manifest=? WHERE batch_id=?",(json.dumps(manifest[::-1]),task))
                    elif change == "slot_order":
                        db.execute("UPDATE files SET seq=(SELECT MAX(seq)+1 FROM files) WHERE batch_id=? AND event_id=?",(task,f"{rid}:0"))
                    elif change == "missing_last":
                        db.execute("DELETE FROM files WHERE batch_id=? AND event_id=?",(task,f"{rid}:1"))
                    elif change == "extra_slot":
                        db.execute("INSERT INTO files(scope,event_id,batch_id,filename,digest,content) SELECT scope,?,batch_id,filename,digest,content FROM files WHERE batch_id=? AND event_id=?",(f"{rid}:2",task,f"{rid}:1"))
                    elif change == "wrong_thread":
                        other = self.store.new_thread("同名会话")["id"]
                        db.execute("UPDATE workbench_chat_task_links SET assistant_thread_id=? WHERE task_id=?",(other,task))
                    elif change == "phone_reservation":
                        db.execute("INSERT INTO native_attachment_reservations SELECT id,scope,?,expected,zeroblob(32),zeroblob(32) FROM batches WHERE id=?",(self.thread,task))
                    else:
                        db.execute("INSERT INTO workbench_feishu_jobs(id,scope) VALUES(?,?)",(task,'scope:'+rid))
                with patch.object(owners,"originals",side_effect=AssertionError("no read")):
                    self.assertFalse(self.o.current(r))
                    self.assertIsNone(self.o.prepare(p,build))
                    self.assertIsNone(self.o.begin())

    def test_byte_budgets_apply_to_complete_batch_without_silent_truncation(self):
        for sizes,eligible in [((8192,8192),True),((8193,),False),((8192,8192,1),False)]:
            with self.subTest(sizes=sizes):
                docs = tuple(("预算.txt",bytes([65+i])*n) for i,n in enumerate(sizes))
                self.s = replace(self.s,task_id=self.batch(self.thread,docs))
                with patch.object(owners,"originals",side_effect=AssertionError("no read during selection")):
                    self.assertEqual(self.o.begin() is not None,eligible)

    def test_variable_batch_revocation_and_reopen_never_regrant_a_claim(self):
        docs = tuple(("duplicate.txt",b"identical") for _ in range(8))
        self.s = replace(self.s,task_id=self.batch(self.thread,docs))
        r,p,first = self.prepared()
        self.assertTrue(self.o.revoke(r))
        self.assertFalse(first.claim_send(first.request.intent))
        r,p,second = self.prepared()
        self.assertTrue(second.claim_send(second.request.intent))
        self.assertTrue(self.o.revoke(p))
        self.assertIsNone(self.o.verify(p,build))
        self.o.close()
        self.wb.close()
        self.wb=Workbench(self.path)
        new=owners.AttachmentModelOwner(self.wb, lambda:self.s)
        with patch.object(owners,"originals",side_effect=AssertionError("no read during recovery")):
            self.assertEqual(new.begin().prior_status,"attempted")
            self.assertIsNone(new.allow(new.begin(),confirmed=True))
        row = self.wb.db.execute(f"SELECT * FROM {owners._TABLE}").fetchone()
        self.assertEqual(tuple(row.keys()),("task","registration","status"))
        self.assertEqual(row["task"],self.s.task_id)

    def test_source_eligibility_is_metadata_only_and_does_not_replace_consent(self):
        other = self.store.new_thread("同名会话")["id"]
        mixed = self.batch(self.thread,(("a.txt",b"one"),("b.log",b"two")))
        rg,p = self.grant()
        with patch.object(owners,"originals",side_effect=AssertionError("no body read")):
            probe = lambda thread,task: owners.source_eligibility(self.wb,thread,task,77)
            self.assertEqual(probe(self.thread,self.task),"eligible")
            self.assertEqual(probe(self.thread,mixed),"unsupported")
            self.assertEqual(probe(other,mixed),"unavailable")
            self.assertEqual(owners.source_eligibility(self.wb,self.thread,self.task,True),"unavailable")
            with self.wb.lock:
                self.wb.db.execute("UPDATE outbox SET payload='{}' WHERE batch_id=?",(mixed,))
            self.assertEqual(probe(self.thread,mixed),"unavailable")
            with closing(sqlite3.connect(self.path)) as external:
                external.execute("BEGIN EXCLUSIVE")
                start=monotonic()
                self.assertEqual(probe(self.thread,self.task),"unavailable")
                self.assertLess(monotonic()-start,.75)
                external.rollback()
            self.assertEqual(self.wb.db.execute("PRAGMA busy_timeout").fetchone()[0],20000)
            self.assertTrue(self.o.current(rg))
        self.assertIsNotNone(self.o.prepare(p,build))

    def test_mixed_office_ordinary_registration_reads_every_original_once_each_side(self):
        from evidence.office.docx_fixture import document
        from test_xlsx_intake import packed

        docs = (("记录.docx", document("负责人：雪松")), ("同名.TXT", b"keeper: birch"),
                ("记录.docx", document("负责人：青竹")), ("登记.XLSX", packed()))
        task = self.batch(self.thread, docs)
        self.s = replace(self.s, task_id=task, selection_generation=2)
        expected = tuple((n, b, hash_(b)) for n, b in docs)
        metadata = tuple((n, len(b), d) for n, b, d in expected)
        with patch.object(owners, "originals", wraps=owners.originals) as bodies:
            self.assertEqual(owners.source_eligibility(self.wb, self.thread, task, 2), "eligible")
            review = self.o.begin()
            self.assertEqual(review.sources, metadata)
            self.assertTrue(self.o.current(review))
            self.assertIsNone(self.o.allow(review, confirmed=False))
            forged = replace(review, sources=metadata[::-1])
            self.assertIsNone(self.o.allow(forged, confirmed=True))
            permit = self.o.allow(review, confirmed=True)
            self.assertEqual(bodies.call_count, 0)

            def builder(r, q, rows):
                self.assertEqual(rows, expected)
                return build(r, q, rows)

            proof = self.o.prepare(permit, builder)
            self.assertIsNotNone(proof)
            self.assertEqual(proof.request.intent.sources, metadata)
            self.assertEqual(bodies.call_count, 1)
            self.assertIsNone(self.wb.db.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                                                (owners._TABLE,)).fetchone())
            self.assertTrue(proof.claim_send(proof.request.intent))
            self.assertFalse(proof.claim_send(proof.request.intent))
            self.assertEqual(self.o.verify(permit, lambda r, q, rows: rows), expected)
            self.assertIsNone(self.o.verify(permit, builder))
            self.assertTrue(self.o.finish(permit, "received"))
            self.o.close()
            self.wb.close()
            self.wb = Workbench(self.path)
            recovered = owners.AttachmentModelOwner(self.wb, lambda: self.s)
            old = recovered.begin()
            self.assertEqual((old.sources, old.prior_status), (metadata, "received"))
            self.assertIsNone(recovered.allow(old, confirmed=True))
            self.assertEqual(bodies.call_count, 2)
            self.model.assert_not_called()

    def test_metadata_admits_unknown_layout_only_for_review_no_partial_request(self):
        from attachment_office_sources import read_office_units
        from evidence.office.docx_fixture import document
        from evidence.office.xlsx_fixture import synthetic_workbook
        # The ordinary intake accepts this workbook; its merge/formula falls
        # outside the narrowly proven source layout for optional local Q&A.
        docs = (("先收.docx", document("负责人：雪松")), ("后收.xlsx", synthetic_workbook()))
        self.s = replace(self.s, task_id=self.batch(self.thread, docs))
        built = Mock()
        def builder(r, q, rows):
            read_office_units(rows, sealed_manifest=tuple((n, d) for n, size, d in r.sources))
            built()
            return build(r, q, rows)

        with patch.object(owners, "originals", wraps=owners.originals) as bodies:
            self.assertEqual(owners.source_eligibility(self.wb, self.thread, self.s.task_id, 1), "eligible")
            review, permit = self.grant()
            self.assertEqual(bodies.call_count, 0)
            self.assertIsNone(self.o.prepare(permit, builder))
            self.assertIsNone(self.o.prepare(permit, build))
            self.assertIsNone(self.o.verify(permit, built))
            self.assertEqual(bodies.call_count, 1)
            built.assert_not_called()
        self.assertIsNone(self.wb.db.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                                            (owners._TABLE,)).fetchone())
        self.model.assert_not_called()

    def test_office_raw_budgets_at_boundaries_and_unknown_suffix_never_authorizes(self):
        # Numeric boundary tests for the helper shared by the metadata and
        # post-grant read. Separately, exercise ordinary registrations above.
        def pins(*sizepairs):
            return tuple((f"页{n}.{suffix}", size, "a"*64) for n,(suffix,size) in enumerate(sizepairs))
        office = 256*1024
        for sizes in ((("docx",office),)*4, (("txt",8192),)*2,
                      (("txt",8192),)*3 + (("xlsx",1),)):
            owners._raw_budget(pins(*sizes))
        for sizes in ((("xlsx",office),)*4+(("txt",1),), (("docx",office+1),),
                      (("xlsx",0),), (("txt",8193),("docx",1)),
                      (("txt",8192),)*2+(("txt",1),), (("docx",1),("docm",1))):
            with self.subTest(sizes=sizes), self.assertRaises(owners._Unsupported):
                owners._raw_budget(pins(*sizes))

    def test_mixed_office_changed_bytes_with_same_size_and_name_block_each_read(self):
        from evidence.office.docx_fixture import document
        from test_xlsx_intake import packed

        docs = (("记录.docx", document("负责人：青竹")), ("登记.xlsx", packed()), ("末尾.txt", b"final"))
        for before_claim in (True, False):
            with self.subTest(before_claim=before_claim):
                self.s = replace(self.s, task_id=self.batch(self.thread, docs))
                r, p = self.grant()
                if not before_claim:
                    proof = self.o.prepare(p, build)
                    self.assertTrue(proof.claim_send(proof.request.intent))
                with self.wb.lock, self.wb.db as db:
                    db.execute("UPDATE files SET content=? WHERE batch_id=? AND event_id LIKE '%:1'",
                               (b"?"*len(docs[1][1]), self.s.task_id))
                reader = Mock(side_effect=AssertionError("must not accept changed bytes"))
                if before_claim:
                    self.assertIsNone(self.o.prepare(p, reader))
                    self.assertIsNone(self.wb.db.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                                                        (owners._TABLE,)).fetchone())
                else:
                    self.assertIsNone(self.o.verify(p, reader))
                    self.assertTrue(self.o.finish(p, "withheld"))
                reader.assert_not_called()
        self.model.assert_not_called()

    def test_mebibyte_of_complete_zip_originals_is_not_a_mebibyte_of_model_text(self):
        from test_xlsx_intake import packed, parts, SHEET, ZIP_STORED
        # Real, readable OOXML; harmless whitespace between XML elements lets
        # us reach the raw cap without inflating the single literal in A1.
        entries = parts()
        size = 256 * 1024
        base = packed(entries, compression=ZIP_STORED)
        entries[SHEET] = entries[SHEET].replace("<sheetData>", " "*(size-len(base)) + "<sheetData>")
        full = packed(entries, compression=ZIP_STORED)
        self.assertEqual(len(full), size)
        four = (("同名.xlsx", full),)*4
        self.s = replace(self.s, task_id=self.batch(self.thread, four))
        r, p = self.grant()
        proof = self.o.prepare(p, build)
        self.assertEqual(proof.request.intent.sources, (("同名.xlsx", size, hash_(full)),)*4)
        self.assertTrue(proof.claim_send(proof.request.intent))
        self.assertEqual(self.o.verify(p, lambda r, q, rows: tuple(len(b) for _, b, _ in rows)), (size,)*4)
        self.assertTrue(self.o.finish(p, "received"))
        self.s = replace(self.s, task_id=self.batch(self.thread, four + (("多一字节.txt", b"a"),)))
        with patch.object(owners, "originals", side_effect=AssertionError("no unauthorized partial batch")):
            self.assertEqual(owners.source_eligibility(self.wb, self.thread, self.s.task_id, 3), "unsupported")
            self.assertIsNone(self.o.begin())
        self.model.assert_not_called()
