"""Explicit local action decisions cannot inherit authority from a restored service.

Real loopback/SQLite, and synthetic files confined to TemporaryDirectory.
The legacy request shape is intentionally still supported for local callers.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
import test_task_alerts as fixtures


ROUTE=BASE+"/actions"
TEXT="# Synthetic approval scope\n仅用于本地验收。"


class ActionDecisionEpoch(unittest.TestCase):
    def request(self, service, path, payload=None, expected=200):
        return fixtures.TaskAlertsTests().request(service.server_port,path,payload,expected)

    @contextmanager
    def restored(self, *, relocated=False):
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            active,backup,prior=root/"active.sqlite",root/"backup.sqlite",root/"prior.sqlite"
            with fixtures.running_httpd(active) as original:
                epoch=self.request(original,BASE)["memory_create_epoch"]
                previews=[self.request(original,ROUTE,
                            {"title":"同名合成写入预览","text":TEXT,
                             "request_id":uuid4().hex,"epoch":epoch})
                          for _ in range(2)]
                self.assertTrue(all(p["state"]=="pending" for p in previews))
                self.assertFalse(original.assistant.actions.root.exists())
                with original.assistant.store._lock,closing(sqlite3.connect(backup)) as copied:
                    original.assistant.store._db.backup(copied)
            # Both databases are real files. A cleanly stopped service
            # leaves no live writer while a pre-decision backup is restored.
            self.assertFalse(active.samefile(backup))
            if relocated:
                selected=backup
            else:
                os.replace(active,prior)
                os.replace(backup,active)
                self.assertFalse(active.samefile(prior))
                selected=active
            with fixtures.running_httpd(selected) as service:
                current=self.request(service,BASE)
                self.assertNotEqual(current["memory_create_epoch"],epoch)
                self.assertEqual({p["id"]:p for p in current["actions"]},{p["id"]:p for p in previews})
                artifacts=service.assistant.actions.root
                self.assertFalse(artifacts.exists())
                yield service,epoch,current["memory_create_epoch"],previews,artifacts
            with closing(sqlite3.connect((active if relocated else prior).as_uri()+"?mode=ro",uri=True)) as db:
                self.assertEqual(db.execute("SELECT state FROM local_markdown_actions ORDER BY id").fetchall(),
                                 [("pending",),("pending",)])

    @staticmethod
    def decision(preview, approve, epoch=None):
        payload={"id":preview["id"],"binding":preview["binding"],"approve":approve}
        if epoch is not None:payload["epoch"]=epoch
        return payload

    def test_relocated_legacy_binding_still_denies_both_decisions(self):
        with self.restored(relocated=True) as (service,_,__,previews,artifacts):
            for p,approve in zip(previews,(True,False)):
                self.request(service,ROUTE,self.decision(p,approve),expected=400)
            self.assertFalse(artifacts.exists())
            self.assertTrue(all(p["state"]=="pending" for p in self.request(service,BASE)["actions"]))

    def test_same_path_restored_scoped_stale_decisions_refused_before_file_or_state(self):
        with self.restored() as (service,old_epoch,epoch,previews,artifacts):
            with patch.object(service.assistant.actions,"decide",wraps=service.assistant.actions.decide) as dispatch:
                for p,approve in zip(previews,(True,False)):
                    result=self.request(service,ROUTE,self.decision(p,approve,old_epoch),expected=400)
                    self.assertIn("本机服务已变化",result["error"])
                # No call into the decision transaction or publisher.
                dispatch.assert_not_called()
            self.assertFalse(artifacts.exists())
            self.assertTrue(all(p["state"]=="pending" for p in self.request(service,BASE)["actions"]))
            # Correct epoch does not loosen the existing exact binding.
            wrong={**self.decision(previews[0],True,epoch),"binding":"f"*64}
            self.request(service,ROUTE,wrong,expected=400)
            self.assertFalse(artifacts.exists())
            self.assertTrue(all(p["state"]=="pending" for p in self.request(service,BASE)["actions"]))
            # Only a fresh current approval can publish the chosen original.
            fresh=self.request(service,ROUTE,self.decision(previews[0],True,epoch))
            self.assertEqual(fresh["state"],"written")
            file=artifacts/(previews[0]["id"]+".md")
            self.assertEqual(file.read_bytes(),TEXT.encode())
            self.assertEqual(list(artifacts.glob("*.md")),[file])
            # Matching current scoped retry does not overwrite or duplicate.
            stat=file.stat()
            self.assertEqual(self.request(service,ROUTE,self.decision(previews[0],True,epoch)),fresh)
            self.assertEqual(file.stat().st_mtime_ns,stat.st_mtime_ns)
            self.assertEqual(file.stat().st_ino,stat.st_ino)
            declined=self.request(service,ROUTE,self.decision(previews[1],False,epoch))
            self.assertEqual(declined["state"],"rejected")
            self.assertEqual(list(artifacts.glob("*.md")),[file])
            # Legacy shape remains a deliberately distinct explicit API.
            legacy=self.request(service,ROUTE,{"title":"合成兼容预览","text":TEXT})
            self.assertEqual(self.request(service,ROUTE,self.decision(legacy,False))["state"],"rejected")
            self.assertEqual(list(artifacts.glob("*.md")),[file])

    def baseline_wire_witness(self):
        # Old ordinary Web sends this unscoped wire shape. Exercise it once
        # on the unmodified baseline, not as a proposed safer contract.
        with self.restored() as (service,_,__,previews,artifacts):
            written=self.request(service,ROUTE,self.decision(previews[0],True))
            rejected=self.request(service,ROUTE,self.decision(previews[1],False))
            self.assertEqual((written["state"],rejected["state"]),("written","rejected"))
            self.assertEqual((artifacts/(previews[0]["id"]+".md")).read_bytes(),TEXT.encode())
            print("BASELINE_OLD_WIRE_APPROVAL_WROTE_RESTORED=1 DECLINE_CHANGED_RESTORED=1",flush=True)


if __name__=="__main__":
    import sys
    if sys.argv[1:]==["--legacy-witness"]:
        ActionDecisionEpoch().baseline_wire_witness()
    else:
        unittest.main()
