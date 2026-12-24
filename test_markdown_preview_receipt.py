"""Synthetic SQLite-only tests. A preview/replay cannot authorize a write."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from approved_action import MarkdownActions, _binding


KEY = "39" * 16
OTHER = "7a" * 16
TITLE = "Synthetic receipt"
BODY = "# Synthetic\ntext  \n"


class PreviewReceipt(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(home) / "workspace.sqlite"
        sqlite3.connect(self.path).close()

    def open(self):
        return MarkdownActions(self.path)

    def preview(self, service, key=KEY, title=TITLE, body=BODY):
        return service.propose(title, body, request_id=key)

    def assertReadOnly(self, service, expected):
        # Read even terminal receipts without a new INSERT/UPDATE, executing
        # a previously approved grant or recreating the destination.
        before = service.db.total_changes
        with patch.object(service, "_execute", side_effect=AssertionError("no execution")), \
                patch.object(service, "_publish", side_effect=AssertionError("no publication")), \
                patch.object(service, "_ensure_root", side_effect=AssertionError("no directory creation")):
            self.assertEqual(self.preview(service), expected)
            self.assertEqual(service.action_receipt(KEY), expected)
        self.assertEqual(service.db.total_changes, before)
        self.assertEqual(service.list(), [expected])

    def test_canonical_replay_exact_read_and_legacy_two_independent_ids(self):
        with closing(self.open()) as s:
            first = self.preview(s, title="  "+TITLE+"  ", body=BODY.replace("\n","\r\n"))
            self.assertEqual((first["id"],first["title"],first["text"],first["state"]),
                             (KEY,TITLE,BODY,"pending"))
            self.assertEqual(Path(first["destination"]),s.root/(KEY+".md"))
            self.assertReadOnly(s,first)
            with self.assertRaises(ValueError):
                s.action_receipt(OTHER)
            self.assertFalse(s.root.exists())
            a,b=s.propose(TITLE,BODY),s.propose(TITLE,BODY)
            self.assertEqual(len({a["id"],b["id"],KEY}),3)
            # The strict receipt path also recognizes a canonical row
            # originally created through the legacy, server-generated ID.
            self.assertEqual(s.action_receipt(a["id"]),a)
            self.assertEqual(self.preview(s,key=a["id"]),a)
            self.assertEqual(len(s.list()),3)
            self.assertFalse(s.root.exists())

    def test_strict_id_and_content_mismatch_create_nothing(self):
        invalid = [None, True, 123, "", "a"*31, "a"*33, "A"*32, "x"*32,
                   KEY+"\n", " "+KEY, KEY+" ", b"1"*32, "../"+KEY]
        with closing(self.open()) as s:
            for key in invalid:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    self.preview(s,key=key)
                with self.assertRaises(ValueError):
                    s.action_receipt(key)
            self.assertEqual(s.list(),[])
            first=self.preview(s)
            for title,body in ((TITLE+" different",BODY),(TITLE,BODY+"different")):
                with self.assertRaises(ValueError):
                    self.preview(s,title=title,body=body)
            self.assertReadOnly(s,first)
            self.assertFalse(s.root.exists())

    def test_separate_connections_racing_same_id_return_exact_same_receipt(self):
        with closing(self.open()) as a, closing(self.open()) as b, ThreadPoolExecutor(2) as pool:
            enter=Barrier(2,timeout=5)
            def issue(service):
                enter.wait()
                return self.preview(service)
            fa,fb=(pool.submit(issue,s) for s in (a,b))
            one,two=fa.result(10),fb.result(10)
            self.assertEqual(one,two)
            self.assertReadOnly(a,one)
            self.assertEqual(b.list(),[one])
            self.assertFalse(a.root.exists())

    def test_conflicting_concurrent_payloads_cannot_adopt_existing_id(self):
        with closing(self.open()) as a, closing(self.open()) as b, ThreadPoolExecutor(2) as pool:
            enter=Barrier(2,timeout=5)
            def issue(service,body):
                enter.wait()
                try:
                    return self.preview(service,body=body)
                except ValueError:
                    return None
            results=[f.result(10) for f in (
                pool.submit(issue,a,BODY),pool.submit(issue,b,BODY+"other"))]
            self.assertEqual(sum(x is not None for x in results),1)
            winner=next(x for x in results if x is not None)
            self.assertEqual(a.action_receipt(KEY),winner)
            self.assertEqual(b.list(),[winner])
            self.assertFalse(a.root.exists())

    def test_restart_rejected_preview_cannot_resurrect_pending_or_approve(self):
        with closing(self.open()) as s:
            pending=self.preview(s)
            rejected=s.decide(KEY,pending["binding"],False)
        with closing(self.open()) as s:
            self.assertReadOnly(s,rejected)
            self.assertEqual(rejected["state"],"rejected")
            with self.assertRaises(ValueError):
                s.decide(KEY,rejected["binding"],True)
            self.assertFalse(s.root.exists())

    def test_restart_approved_replay_never_implicitly_retries_granted_write(self):
        with closing(self.open()) as s:
            pending=self.preview(s)
            with patch.object(s,"_execute",side_effect=RuntimeError("lost after grant")):
                with self.assertRaises(RuntimeError):
                    s.decide(KEY,pending["binding"],True)
            approved=s.action_receipt(KEY)
            self.assertEqual(approved["state"],"approved")
            self.assertIsNotNone(approved["decided_at"])
            self.assertIsNone(approved["written_at"])
        with closing(self.open()) as s:
            self.assertReadOnly(s,approved)
            self.assertFalse(s.root.exists())

    def test_restart_approved_after_publication_does_not_finalize_or_remove_stage(self):
        with closing(self.open()) as s:
            pending=self.preview(s)
            publish=s._publish
            def interrupted(row):
                publish(row)
                raise RuntimeError("lost after kernel publication")
            with patch.object(s,"_publish",side_effect=interrupted):
                with self.assertRaises(RuntimeError):
                    s.decide(KEY,pending["binding"],True)
            approved=s.action_receipt(KEY)
            self.assertEqual(approved["state"],"approved")
            self.assertEqual(len(list(s.root.iterdir())),2)
            before={p.name:(p.stat().st_ino,p.stat().st_nlink,p.read_bytes())
                    for p in s.root.iterdir()}
        with closing(self.open()) as s:
            self.assertReadOnly(s,approved)
            self.assertEqual({p.name:(p.stat().st_ino,p.stat().st_nlink,p.read_bytes())
                              for p in s.root.iterdir()},before)

    def test_restart_written_is_historical_even_when_file_removed(self):
        with closing(self.open()) as s:
            pending=self.preview(s)
            written=s.decide(KEY,pending["binding"],True)
            self.assertEqual(written["state"],"written")
            output=Path(written["destination"])
            self.assertEqual(output.read_bytes(),BODY.encode())
            output.unlink()
        with closing(self.open()) as s:
            self.assertReadOnly(s,written)
            self.assertFalse(output.exists())
            self.assertEqual(list(s.root.iterdir()),[])

    def test_corrupt_or_incoherent_timestamps_refuse_exact_receipts_without_mutation(self):
        a="2020-12-24T12:00:00.000000+00:00"
        b="2020-12-24T12:00:00.000001+00:00"
        c="2020-12-24T12:00:00.000002+00:00"
        cases=[
            ("pending","2020-02-30T12:00:00.000000+00:00",None,None),
            ("pending","2020-12-24T12:00:00+00:00",None,None),
            ("pending","2020-12-24T12:00:00.000000Z",None,None),
            ("pending","2020-12-24T12:00:00.000000+01:00",None,None),
            ("pending","2020-12-24T12:00:00.000000-00:00",None,None),
            ("pending","2020-12-24 12:00:00.000000+00:00",None,None),
            ("pending",b"not a timestamp",None,None),
            ("pending",a,b,None), ("pending",a,None,c),
            ("approved",a,None,None), ("approved",a,b,c),
            ("approved",b,a,None), ("approved",a,"",None),
            ("rejected",a,None,None), ("rejected",a,b,c),
            ("written",a,None,c), ("written",a,b,None),
            ("written",a,c,b), ("written",a,b,b"invalid")
        ]
        with closing(self.open()) as s:
            pending=self.preview(s)
            for state,created,decided,written in cases:
                with self.subTest(state=state,created=created,decided=decided,written=written):
                    s.db.execute("""UPDATE local_markdown_actions
                        SET state=?,created_at=?,decided_at=?,written_at=? WHERE id=?""",
                        (state,created,decided,written,KEY))
                    snapshot=s.list()[0]  # legacy list semantics are unchanged
                    before=s.db.total_changes
                    with self.assertRaises(ValueError):
                        s.action_receipt(KEY)
                    with self.assertRaises(ValueError):
                        self.preview(s)
                    self.assertEqual(s.db.total_changes,before)
                    self.assertEqual(s.list(),[snapshot])
                    self.assertFalse(s.root.exists())
            # Canonical data/state shapes, including equal microsecond clock
            # timestamps, remain valid without touching the filesystem.
            for state,decided,written in (("pending",None,None),
                    ("rejected",a,None),("approved",a,None),("written",a,a)):
                s.db.execute("""UPDATE local_markdown_actions
                    SET state=?,created_at=?,decided_at=?,written_at=? WHERE id=?""",
                    (state,a,decided,written,KEY))
                self.assertReadOnly(s,s.list()[0])
                self.assertFalse(s.root.exists())

    def test_integrity_checks_read_only_on_tampered_destination_binding_and_content(self):
        with closing(self.open()) as s:
            original=self.preview(s)
            for changes,rebind in (
                    ({"binding":"0"*64},False),
                    ({"binding":b"not a digest"},False),
                    ({"destination":str(self.path.parent/"unauthorized.md")},True),
                    ({"destination":str(s.root/(OTHER+".md"))},True),
                    ({"title":"  "+TITLE},True)):
                with self.subTest(changes=changes):
                    tampered={**original,**changes}
                    if rebind: tampered["binding"]=_binding(tampered)
                    s.db.execute("UPDATE local_markdown_actions SET title=?,text=?,destination=?,binding=? WHERE id=?",
                                 (*[tampered[k] for k in ("title","text","destination","binding")],KEY))
                    before=s.db.total_changes
                    with self.assertRaises(ValueError):
                        self.preview(s)
                    with self.assertRaises(ValueError):
                        s.action_receipt(KEY)
                    self.assertEqual(s.db.total_changes,before)
                    self.assertFalse(s.root.exists())
            # Even a structurally well-formed row with a newly recomputed
            # binding must not be replayed as the original caller's content.
            altered={**original,"text":BODY+"different"}
            altered["binding"]=_binding(altered)
            s.db.execute("UPDATE local_markdown_actions SET title=?,text=?,destination=?,binding=? WHERE id=?",
                         (altered["title"],altered["text"],altered["destination"],altered["binding"],KEY))
            before=s.db.total_changes
            with self.assertRaises(ValueError):
                self.preview(s)
            self.assertEqual(s.db.total_changes,before)
            self.assertFalse(s.root.exists())


if __name__=="__main__":
    unittest.main()
