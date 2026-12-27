"""A real due notification's late receipt may outlive its SQLite workspace.

The replacement is a real pre-dismiss backup, not a fabricated overview. All
reminders are synthetic and ordinary private loopback requests are unchanged.
"""
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import sqlite3
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_followup_completion_plan_webkit import FollowupCompletionPlan
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class DueNotificationEpoch(FollowupCompletionPlan):
    def seed(self):
        now=datetime.now(timezone.utc)
        old=self.srv.assistant
        a,b=[self.api.request(BASE+"/reminders",{"text":"同名合成到期提醒","due_at":(now+timedelta(days=n)).isoformat()}) for n in (1,2)]
        # Actual SQLite scheduler generates the two due alerts. No fake wire.
        old.store.tick(now+timedelta(days=3))
        self.poll()
        notices=old.store.alerts()
        self.assertEqual(len(notices),2)
        target,=[r for r in notices if r["reminder_id"]==a["id"]]
        sibling,=[r for r in notices if r["reminder_id"]==b["id"]]
        self.b.expect("document.querySelector('#alertCount').textContent==='(2)'","two actual due notices")
        self.b.act("document.querySelector('#alertPanel').open=true;"
                   "window.dismissDone=0;const actualDismiss=dismissAlert;"
                   "dismissAlert=async(...args)=>{try{await actualDismiss(...args)}finally{++window.dismissDone}}")
        folder=Path(self.enterContext(TemporaryDirectory()))
        path=folder/"restored.sqlite"
        with old.store._lock,closing(sqlite3.connect(path)) as copied:
            old.store._db.backup(copied)
        restore=AssistantStore(str(path))
        self.addCleanup(restore.close)
        self.addCleanup(setattr,self.srv,"assistant",old)
        replacement=AssistantAPI(restore,actions=None,file_watch=None)
        self.assertNotEqual(old._memory_create_epoch,replacement._memory_create_epoch)
        self.assertEqual(restore.alerts(),notices)
        self.old,self.new,self.target,self.sibling=old,replacement,target,sibling
        self.target_button=self.button_for_notice(target)
        self.sibling_button=self.button_for_notice(sibling)
        self.assertEqual(len(old.store.reminders()),2)

    @staticmethod
    def button_for_notice(row):
        # Pair the real rendered list order from the same applied overview
        # (not by shared caption and not by an assumed list position).
        ident=json.dumps(row["id"])
        return ("[...document.querySelectorAll('#alerts li.record')]"
                f"[state.alerts.findIndex(r=>r.id==={ident})]?.querySelector('button:last-child')")

    def switch(self,poll=True):
        self.srv.assistant=self.new
        if poll:
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}&&"
                          "document.querySelector('#alertCount').textContent==='(2)'","replacement's actual unread overview not applied")

    @contextmanager
    def monitor(self,held=False):
        entered,release=Event(),Event()
        writes=[]
        self.statuses=[]
        original_handle,original_reply=AssistantAPI.handle,Handler.reply
        def handle(api,method,path,payload=None):
            if (api is self.old or api is self.new) and method=="POST" and path==BASE+"/alerts":
                writes.append((api._memory_create_epoch,dict(payload)))
            return original_handle(api,method,path,payload)
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==BASE+"/alerts":
                self.statuses.append(status)
                if held:
                    self.assertEqual((status,body),(200,{"ok":True}))
                    entered.set()
                    if not release.wait(18):
                        raise AssertionError("original committed response was not released")
            return original_reply(handler,status,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            try:
                yield entered,release,writes
            finally:
                release.set()

    def test_delayed_old_ack_must_not_hide_restored_unread_notice(self):
        self.seed()
        with self.monitor(held=True) as (entered,release,writes):
            self.b.act(f"{self.target_button}.click()")
            self.held(entered)
            self.assertEqual(self.old.store.alerts(),[self.sibling])
            self.switch()
            self.drop.set() # A subsequent ordinary feed failure must not disguise lost current notice.
            release.set()
            self.b.expect("window.dismissDone===1","original committed response not delivered")
            self.b.expect("document.querySelector('#alertCount').textContent==='(2)'&&"
                          "!document.querySelector('#notice').textContent.includes('通知已标记为已读。')",
                          "old acknowledgment incorrectly declared new workspace read and hid its unread row")
            self.assertEqual([epoch for epoch,_ in writes],[self.old._memory_create_epoch])
            self.assertEqual({r["id"] for r in self.new.store.alerts()},{self.target["id"],self.sibling["id"]})

    def test_stale_card_after_observed_replacement_cannot_dismiss_original_id(self):
        self.seed()
        with self.monitor() as (_,__,writes):
            self.b.act(f"window.oldDismissCard={self.target_button}")
            self.switch()
            self.b.act("window.oldDismissCard.click()")
            self.b.expect("window.dismissDone===1","captured callback did not return")
            self.assertEqual(writes,[],"old card dispatched into restored workspace")
            self.assertEqual(len(self.new.store.alerts()),2)
            self.b.act(f"{self.target_button}.click()")
            self.b.expect("document.querySelector('#alertCount').textContent==='(1)'","deliberate fresh card did not mark exact notice read")
            self.assertEqual([epoch for epoch,_ in writes],[self.new._memory_create_epoch])
            self.assertEqual(self.new.store.alerts(),[self.sibling])
            self.assertEqual(len(self.old.store.alerts()),2)

    def test_service_replaced_before_poll_blocks_the_epoch_bound_write(self):
        self.seed()
        with self.monitor() as (_,__,writes):
            self.switch(poll=False)
            self.b.act(f"{self.target_button}.click()")
            self.b.expect("window.dismissDone===1&&document.querySelector('#alertCount').textContent==='(2)'&&"
                          "document.querySelector('#notice').textContent.includes('本机服务已变化')",
                          "new service was not protected before browser observed the replacement")
            self.assertEqual(writes,[(self.new._memory_create_epoch,{"id":self.target["id"],"dismiss":True,
                                                                     "epoch":self.old._memory_create_epoch})])
            self.assertEqual(self.statuses,[400])
            self.assertEqual(len(self.new.store.alerts()),2)
            self.assertEqual(len(self.old.store.alerts()),2)


if __name__=="__main__":
    private_display()
    names=("test_delayed_old_ack_must_not_hide_restored_unread_notice",
           "test_stale_card_after_observed_replacement_cannot_dismiss_original_id",
           "test_service_replaced_before_poll_blocks_the_epoch_bound_write")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(DueNotificationEpoch(n) for n in names)).wasSuccessful())
