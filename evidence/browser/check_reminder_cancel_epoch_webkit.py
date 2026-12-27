"""Private real WebKit cancellation cannot bind a restored service to an old choice."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_reminder_cancel_receipt_webkit import ReminderCancel, ROUTE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ReminderCancelEpoch(ReminderCancel):
    def seed(self):
        self.first,self.second=[self.api.request(ROUTE,{"text":"同名合成一次性提醒","due_at":f"2099-09-0{d}T10:00:00Z"})
                               for d in (1,2)]
        self.poll()
        self.fill("另一未提交的提醒草稿","2099-09-04T18:30")
        self.old=self.srv.assistant
        folder=Path(self.enterContext(TemporaryDirectory()))
        path=folder/"independent.sqlite"
        with self.old.store._lock,closing(sqlite3.connect(path)) as copied:
            self.old.store._db.backup(copied)
        store=AssistantStore(str(path));self.addCleanup(store.close)
        self.addCleanup(setattr,self.srv,"assistant",self.old)
        self.new=AssistantAPI(store,actions=None,file_watch=None)
        self.before=self.old.store.reminders()
        self.assertEqual(store.reminders(),self.before)
        self.assertNotEqual(self.old._memory_create_epoch,self.new._memory_create_epoch)
        self.b.act("""window.cancelCount=0;window.checkCount=0;window.confirmCount=0;
          window.confirm=()=>{++window.confirmCount;return true};
          {const cancel=cancelReminder,check=checkReminderCancellation;
           cancelReminder=async(...args)=>{try{await cancel(...args)}finally{++window.cancelCount}};
           checkReminderCancellation=async(...args)=>{try{await check(...args)}finally{++window.checkCount}};}""")

    def switch(self,observed=True):
        self.srv.assistant=self.new
        if observed:
            self.drop.clear();self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}",
                          "new independent actual service not observed")

    @contextmanager
    def capture(self,fail_original=False):
        writes,reads,statuses=[],[],[]
        original_handle,original_reply=AssistantAPI.handle,Handler.reply
        def handle(api,method,path,payload=None):
            if api in (self.old,self.new):
                if method=="POST" and path==ROUTE and payload.get("cancel") is True:
                    writes.append((api._memory_create_epoch,dict(payload)))
                    if fail_original and api is self.old:
                        # Real HTTP reaches the old service but no cancellation
                        # transaction is admitted; the browser cannot know this.
                        raise ValueError("合成未接纳的原撤回请求")
                if method=="GET" and path.startswith(ROUTE+"/"):
                    reads.append((api._memory_create_epoch,path))
            return original_handle(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and ((handler.command=="POST" and handler.path==ROUTE) or
                   (handler.command=="GET" and handler.path.startswith(ROUTE+"/"))):
                statuses.append(status)
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            yield writes,reads,statuses

    def test_unobserved_service_switch_refuses_old_cancel_admission(self):
        self.seed()
        with self.capture() as (writes,reads,statuses):
            self.switch(False)
            self.b.act(f"{self.button(self.first,'撤回提醒')}.click()")
            self.b.expect("window.cancelCount===1","old ordinary cancel did not settle")
            self.assertEqual(self.new.store.reminders(),self.before,
                             "old service choice actually cancelled a restored plan")
            self.assertEqual(self.old.store.reminders(),self.before)
            self.assertEqual(writes,[(self.new._memory_create_epoch,{"id":self.first["id"],"cancel":True,
                "epoch":self.old._memory_create_epoch})])
            self.assertEqual(statuses,[400]);self.assertEqual(reads,[])
            self.cancel_pointer(self.first,self.old._memory_create_epoch)
            self.expect_fields("另一未提交的提醒草稿","2099-09-04T18:30")

    def test_detached_old_card_cannot_choose_new_service_but_fresh_card_can(self):
        self.seed()
        with self.capture() as (writes,reads,statuses):
            self.b.act(f"window.oldReminderButton={self.button(self.first,'撤回提醒')}")
            self.switch()
            self.b.act("window.oldReminderButton.click()")
            self.b.expect("window.cancelCount===1","detached callback did not settle")
            self.assertEqual(self.new.store.reminders(),self.before,
                             "old button was rebound to a restored same-ID plan")
            self.assertEqual(writes,[]);self.assertEqual(reads,[])
            self.b.expect("window.confirmCount===0&&window.oldReminderButton!=="+
                          self.button(self.first,'撤回提醒'),"retired card remained current")
            self.b.act(f"{self.button(self.first,'撤回提醒')}.click()")
            self.b.expect("window.cancelCount===2","fresh cancellation did not settle")
            self.cancelled(self.first)
            self.assertEqual(writes,[(self.new._memory_create_epoch,{"id":self.first["id"],"cancel":True,
                "epoch":self.new._memory_create_epoch})])
            self.assertEqual(statuses,[200])
            self.assertEqual([r["state"] for r in self.new.store.reminders()],["cancelled","scheduled"])
            self.assertEqual(self.old.store.reminders(),self.before)
            self.expect_fields("另一未提交的提醒草稿","2099-09-04T18:30")
            # A new overview of the older genuine service returns its own
            # scheduled plan: neither a success notice nor an old DOM handle
            # may revive authority across an observed service round trip.
            self.srv.assistant=self.old;self.poll()
            self.b.expect("!document.querySelector('#notice').textContent.startsWith('提醒已撤回。')",
                          "old cancellation success was still presented for current scheduled plan")
            self.b.act("window.oldReminderButton.click()")
            self.b.expect("window.cancelCount===3","retired first-service callback did not settle")
            self.assertEqual(len(writes),1)
            self.assertEqual(self.old.store.reminders(),self.before)

    def test_unobserved_exact_read_cannot_claim_an_independent_terminal_row_is_old_receipt(self):
        self.seed()
        old_epoch,new_epoch=self.old._memory_create_epoch,self.new._memory_create_epoch
        exact=ROUTE+"/"+self.first["id"]+"/epoch/"
        self.drop.set()
        try:
            with self.capture(fail_original=True) as (writes,reads,statuses):
                self.b.act(f"{self.button(self.first,'撤回提醒')}.click()")
                self.b.expect("window.cancelCount===1","original actual failed request not guarded")
                self.cancel_pointer(self.first,old_epoch)
                self.assertEqual(self.old.store.reminders(),self.before)
                self.new.store.cancel_reminder(self.first["id"])
                self.switch(False)
                self.b.act(f"{self.button(self.first,'仅核对撤回状态')}.click()")
                self.b.expect("window.checkCount===1","exact read did not settle")
                self.b.expect(f"!!sessionStorage.getItem('dottttt.reminder-cancel.v1')&&"
                              f"!!{self.button(self.first,'仅核对撤回状态')}",
                              "new independent terminal row incorrectly cleared old uncertain pointer")
                self.assertEqual(statuses,[400,400])
                self.assertEqual(reads,[(new_epoch,exact+old_epoch)])
                self.cancel_pointer(self.first,old_epoch)
                self.assertEqual(self.old.store.reminders(),self.before)
                self.switch()
                self.b.act(f"{self.button(self.first,'仅核对撤回状态')}.click()")
                self.b.expect("window.checkCount===2&&document.querySelector('#notice').textContent.includes('原核对编号仍保留')",
                              "explicit current-only scoped read did not distinguish original uncertainty")
                self.cancel_pointer(self.first,old_epoch)
                self.assertEqual(reads,[(new_epoch,exact+old_epoch),(new_epoch,exact+new_epoch)])
                self.assertEqual(statuses,[400,400,200])
                self.assertEqual(writes,[(old_epoch,{"id":self.first["id"],"cancel":True,"epoch":old_epoch})])
                self.expect_fields("另一未提交的提醒草稿","2099-09-04T18:30")
        finally:self.drop.clear()


if __name__=="__main__":
    private_display()
    names=("test_unobserved_service_switch_refuses_old_cancel_admission",
           "test_detached_old_card_cannot_choose_new_service_but_fresh_card_can",
           "test_unobserved_exact_read_cannot_claim_an_independent_terminal_row_is_old_receipt")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(ReminderCancelEpoch(n) for n in names)).wasSuccessful())
