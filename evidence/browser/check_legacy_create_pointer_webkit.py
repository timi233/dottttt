"""A pre-epoch browser pointer is not proof of the current service's identity."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import socket
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_followup_create_receipt_webkit import FollowupCreate
from evidence.browser.check_reminder_create_receipt_webkit import ReminderCreate
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class LegacyCreatePointer(FollowupCreate):
    def scenario(self,area):
        follow=area=="followups"
        prefix="followup" if follow else "reminder"
        route=BASE+"/"+area
        key="dottttt.review-create."+area+".v1"
        stored,reads=[],[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==route and status==200 and (
                        (follow and "followup" in body) or
                        (not follow and body.get("state")=="scheduled")):
                    stored.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(route+"/"):
                    reads.append((handler.path,status))
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                if follow:
                    self.fill();self.submit()
                else:
                    ReminderCreate.fill(self);ReminderCreate.click_submit(self)
                self.b.expect(f"document.querySelector('#notice').textContent.includes('{('跟进' if follow else '提醒')}保存未确认')&&"+
                              f"document.querySelector('#{prefix}ReviewPending:not([hidden])')",
                              "genuine lost create did not retain pointer")
                [receipt]=stored
                row=receipt["followup"] if follow else receipt
                # Migration fixture: precisely the previous persisted
                # schema (no epoch) and the genuine original ID/digest.
                self.b.act(f"{{const key={json.dumps(key)},p=JSON.parse(sessionStorage.getItem(key));delete p.epoch;"
                           "sessionStorage.setItem(key,JSON.stringify(p));window.retiringLegacyPage=true}")
                self.b.expect("window.retiringLegacyPage===true","old page marker not armed")
                old=self.srv.assistant
                folder=Path(self.enterContext(TemporaryDirectory()))
                db=folder/"restored.sqlite"
                with old.store._lock,closing(sqlite3.connect(db)) as backup:
                    old.store._db.backup(backup)
                restore=AssistantStore(str(db))
                self.addCleanup(restore.close)
                self.addCleanup(setattr,self.srv,"assistant",old)
                replacement=AssistantAPI(restore,actions=None,file_watch=None)
                self.assertNotEqual(old._memory_create_epoch,replacement._memory_create_epoch)
                self.srv.assistant=replacement
                self.api.request(route,{"id":row["id"],("complete" if follow else "cancel"):True})
                current=restore.notification_snapshot()
                original_state=old.store.notification_snapshot()
                self.assertNotEqual(current,original_state)
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                self.b.expect("window.retiringLegacyPage!==true&&state.ready&&window.testPoll&&document.querySelector('#send:not(:disabled)')&&"+
                              f"state.memory_create_epoch==={json.dumps(replacement._memory_create_epoch)}&&"+
                              f"document.querySelector('#{prefix}ReviewPending:not([hidden])')",
                              "fresh replacement document did not retain historical pointer")
                self.b.act(f"document.querySelector('#{prefix}ReviewCheck').click()")
                self.b.expect(f"!document.querySelector('#{prefix}ReviewCheck').disabled&&("+
                              "document.querySelector('#notice').textContent.includes('已按原编号核对')||"+
                              f"document.querySelector('#{prefix}ReviewStatus').textContent.includes('缺少服务身份'))",
                              "legacy check did not settle")
                self.assertEqual(reads,[],"unbound historical lookup dispatched a real exact request to replacement")
                self.b.expect(f"!document.querySelector('#{prefix}ReviewCheck').disabled&&"+
                              f"document.querySelector('#{prefix}ReviewPending:not([hidden])')&&"+
                              f"document.querySelector('#{prefix}ReviewStatus').textContent.includes('缺少服务身份')",
                              "old unbound pointer incorrectly accepted another service's exact record")
                self.assertEqual(reads,[])
                self.assertEqual(restore.notification_snapshot(),current)
                self.assertEqual(old.store.notification_snapshot(),original_state)
                # Explicit discard is not a delete or mutation and will not
                # hide the genuine current row even if refresh is unavailable.
                self.drop.set()
                self.b.act(f"window.confirm=()=>true;document.querySelector('#{prefix}ReviewForget').click()")
                self.b.expect(f"document.querySelector('#{prefix}ReviewPending').hidden&&"+
                              f"state.{area}.some(r=>r.id==={json.dumps(row['id'])})",
                              "explicit discard removed the current workspace's record")
                self.assertEqual(reads,[])
                self.assertEqual(restore.notification_snapshot(),current)
                self.assertEqual(old.store.notification_snapshot(),original_state)
                # Legacy API itself remains supported; the new UI refuses
                # to treat it as proof of an old unknown service.
                legacy=self.api.request(route+"/"+row["id"])
                self.assertEqual((legacy["followup"] if follow else legacy)["state"],
                                 "done" if follow else "cancelled")
            finally:
                self.drop.clear()

    def test_legacy_followup_pointer_stays_unconfirmed_without_epoch(self):
        self.scenario("followups")

    def test_legacy_reminder_pointer_stays_unconfirmed_without_epoch(self):
        self.scenario("reminders")


if __name__=="__main__":
    private_display()
    names=("test_legacy_followup_pointer_stays_unconfirmed_without_epoch",
           "test_legacy_reminder_pointer_stays_unconfirmed_without_epoch")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(LegacyCreatePointer(n) for n in names)).wasSuccessful())
