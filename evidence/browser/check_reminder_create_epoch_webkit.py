"""Ordinary one-time reminder creation/readback across independent SQLite services."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import socket
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from evidence.browser.check_reminder_create_receipt_webkit import ReminderCreate, ROUTE, TEXT
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ReminderCreateEpoch(ReminderCreate):
    def copy(self):
        old=self.srv.assistant
        folder=Path(self.enterContext(TemporaryDirectory()))
        db=folder/"backup.sqlite"
        with old.store._lock,closing(sqlite3.connect(db)) as copied:
            old.store._db.backup(copied)
        store=AssistantStore(str(db))
        self.addCleanup(store.close)
        self.addCleanup(setattr,self.srv,"assistant",old)
        self.old,self.new=old,AssistantAPI(store,actions=None,file_watch=None)
        self.assertNotEqual(old._memory_create_epoch,self.new._memory_create_epoch)
        self.original=old.store.notification_snapshot()
        self.assertEqual(store.notification_snapshot(),self.original)

    def seed(self):
        due=(datetime.now(timezone.utc)+timedelta(days=2)).isoformat()
        for _ in range(2):
            self.api.request(ROUTE,{"text":TEXT.strip(),"due_at":due})
        self.poll()

    def test_unobserved_service_switch_before_save_does_not_insert_plan(self):
        self.seed();self.copy();self.fill()
        writes,status=[],[]
        handle,reply=AssistantAPI.handle,Handler.reply
        def observe(api,method,path,payload=None):
            if api in (self.old,self.new) and method=="POST" and path==ROUTE:
                writes.append((api._memory_create_epoch,dict(payload)))
            return handle(api,method,path,payload)
        def witness(handler,code,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE:
                status.append(code)
            return reply(handler,code,body,html)
        with patch.object(AssistantAPI,"handle",observe),patch.object(Handler,"reply",witness):
            self.srv.assistant=self.new
            self.click_submit()
            self.b.expect("!document.querySelector('#remForm button').disabled&&"+
                          "document.querySelector('#notice').textContent.includes('提醒')",
                          "original create callback did not settle")
            self.assertEqual(self.old.store.notification_snapshot(),self.original)
            self.assertEqual(self.new.store.notification_snapshot(),self.original,
                             "old reminder create actually wrote into replacement")
            self.assertEqual(status,[400])
            self.assertEqual(writes[0][1]["epoch"],self.old._memory_create_epoch)
            self.b.expect("!document.querySelector('#reminderReviewPending').hidden&&document.querySelector('#remText').value!==''",
                          "uncertain reminder lost original form or pointer")
            self.poll()
            self.b.act("document.querySelector('#reminderReviewCheck').click()")
            self.b.expect("document.querySelector('#reminderReviewStatus').textContent.includes('本机服务已变化')",
                          "old pointer became confirmation authority in replacement")
            self.b.act("window.confirm=()=>true;document.querySelector('#reminderReviewForget').click()")
            self.b.expect("document.querySelector('#reminderReviewPending').hidden","explicit abandon did not retire pointer")
            self.poll();self.click_submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('提醒已设定')","fresh choice not saved")
            self.assertEqual(status,[400,200])
            self.assertNotEqual(writes[0][1]["request_id"],writes[1][1]["request_id"])
            self.assertEqual(writes[1][1]["epoch"],self.new._memory_create_epoch)
            self.assertEqual(self.old.store.notification_snapshot(),self.original)
            self.assertEqual(len(self.new.store.reminders()),3)

    def test_unobserved_switch_does_not_confirm_another_service_exact_read(self):
        self.seed();self.fill()
        saved,reads=[],[]
        original=Handler.reply
        def reply(handler,code,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==ROUTE and code==200 and body.get("state")=="scheduled":
                    saved.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(ROUTE+"/"):
                    reads.append((handler.path,code))
            return original(handler,code,body,html)
        with patch.object(Handler,"reply",reply):
            self.click_submit()
            self.b.expect("!document.querySelector('#remForm button').disabled&&"+
                          "document.querySelector('#notice').textContent.includes('提醒保存未确认')",
                          "lost actual create not flagged")
            [row]=saved
            self.copy()
            self.srv.assistant=self.new
            self.api.request(ROUTE,{"id":row["id"],"cancel":True})
            self.assertEqual(self.new.store.reminder_receipt(row["id"])["state"],"cancelled")
            self.assertEqual(self.old.store.reminder_receipt(row["id"])["state"],"scheduled")
            self.b.act("document.querySelector('#reminderReviewCheck').click()")
            self.b.expect("!document.querySelector('#reminderReviewCheck').disabled","old exact read did not settle")
            self.b.expect("!document.querySelector('#reminderReviewPending').hidden&&createdReminders.size===0",
                          "exact lookup of restored terminal plan falsely confirmed original plan")
            self.assertEqual(reads,[(ROUTE+"/"+row["id"]+"/epoch/"+self.old._memory_create_epoch,400)])
            self.assertEqual(len(saved),1)


if __name__=="__main__":
    private_display()
    names=("test_unobserved_service_switch_before_save_does_not_insert_plan",
           "test_unobserved_switch_does_not_confirm_another_service_exact_read")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(ReminderCreateEpoch(n) for n in names)).wasSuccessful())
