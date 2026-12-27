"""Ordinary follow-up creation and its request ID are scoped to one service."""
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
from evidence.browser.check_followup_create_receipt_webkit import FollowupCreate, ROUTE, TEXT, STEP
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class FollowupCreateEpoch(FollowupCreate):
    def seed(self):
        self.due=(datetime.now(timezone.utc)+timedelta(days=3)).isoformat()
        self.old=self.srv.assistant
        # Real same-caption siblings already exist; matching their labels
        # and times does not authorize an old create in another workspace.
        for _ in range(2):
            self.api.request(ROUTE,{"text":TEXT.strip(),"next_step":STEP.strip(),"due_at":self.due})
        self.poll()
        self.initial=self.old.store.notification_snapshot()
        folder=Path(self.enterContext(TemporaryDirectory()))
        db=folder/"replacement.sqlite"
        with self.old.store._lock,closing(sqlite3.connect(db)) as backup:
            self.old.store._db.backup(backup)
        store=AssistantStore(str(db))
        self.addCleanup(store.close)
        self.addCleanup(setattr,self.srv,"assistant",self.old)
        self.new=AssistantAPI(store,actions=None,file_watch=None)
        self.assertNotEqual(self.old._memory_create_epoch,self.new._memory_create_epoch)
        self.assertEqual(store.notification_snapshot(),self.initial)

    def switch(self,poll=True):
        self.srv.assistant=self.new
        if poll:
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}",
                          "actual replacement service not applied")

    @contextmanager
    def capture(self):
        writes,status=[],[]
        real_handle,real_reply=AssistantAPI.handle,Handler.reply
        def handle(api,method,path,payload=None):
            if api in (self.old,self.new) and method=="POST" and path==ROUTE:
                writes.append((api._memory_create_epoch,dict(payload)))
            return real_handle(api,method,path,payload)
        def reply(handler,code,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==ROUTE:
                status.append(code)
            return real_reply(handler,code,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",reply):
            yield writes,status

    def assert_untouched(self):
        self.assertEqual(self.old.store.notification_snapshot(),self.initial)
        self.assertEqual(self.new.store.notification_snapshot(),self.initial,
                         "old create actually mutated the replacement workspace")

    def test_unseen_switch_before_create_rejects_and_retains_original_form(self):
        self.seed();self.fill()
        with self.capture() as (writes,status):
            self.switch(poll=False)
            self.submit()
            self.b.expect("!document.querySelector('#followupForm button').disabled&&"+
                          "document.querySelector('#notice').textContent.includes('跟进')","create callback did not settle")
            self.assert_untouched()
            self.assertEqual(status,[400])
            [entry]=writes
            self.assertEqual((entry[0],entry[1]["epoch"]),(self.new._memory_create_epoch,self.old._memory_create_epoch))
            self.b.expect("!document.querySelector('#followupReviewPending').hidden&&document.querySelector('#followText').value!==''",
                          "failed old entry did not retain submitted scope and form")
            self.poll();self.check()
            self.b.expect("document.querySelector('#followupReviewStatus').textContent.includes('本机服务已变化')",
                          "new service was allowed to confirm old pointer")
            self.assertEqual(len(writes),1)
            self.b.act("window.confirm=()=>true;document.querySelector('#followupReviewForget').click()")
            self.b.expect("document.querySelector('#followupReviewPending').hidden","explicit abandon did not retire pointer")
            self.poll();self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进已记录')&&"+
                          "!document.querySelector('#followupForm button').disabled","distinct explicit new choice did not save")
            self.assertEqual(status,[400,200])
            self.assertEqual(len(writes),2)
            self.assertNotEqual(writes[0][1]["request_id"],writes[1][1]["request_id"])
            self.assertEqual(writes[1][1]["epoch"],self.new._memory_create_epoch)
            self.assertEqual(self.old.store.notification_snapshot(),self.initial)
            self.assertEqual(len(self.new.store.followups()),3)
            self.assertEqual(len(self.new.store.reminders()),3)

    def test_late_digest_cannot_submit_after_new_scope_seen(self):
        self.seed();self.fill(time="")
        self.b.act("{const actual=crypto.subtle.digest.bind(crypto.subtle);window.releaseCreateDigest=null;"
                   "crypto.subtle.digest=(...args)=>new Promise(resolve=>window.releaseCreateDigest=()=>{"
                   "crypto.subtle.digest=actual;actual(...args).then(resolve)})}")
        with self.capture() as (writes,status):
            self.submit()
            self.b.expect("typeof window.releaseCreateDigest==='function'","real create digest did not reach boundary")
            self.switch()
            self.b.act("window.releaseCreateDigest()")
            self.b.expect("!document.querySelector('#followupForm button').disabled&&"
                          "document.querySelector('#notice').textContent.includes('没有提交')",
                          "obsolete digest generated a write")
            self.assertEqual((writes,status),([],[]))
            self.assert_untouched()
            self.b.expect("document.querySelector('#followupReviewPending').hidden&&"+
                          f"document.querySelector('#followText').value==={json.dumps(TEXT)}&&"+
                          f"document.querySelector('#followStep').value==={json.dumps(STEP)}",
                          "old original text lost after observed switch")
            # Exactly one deliberate current untimed submission succeeds.
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进已记录')","current untimed create not saved")
            self.assertEqual(status,[200])
            self.assertEqual(writes[0][1]["epoch"],self.new._memory_create_epoch)
            self.assertNotIn("due_at",writes[0][1])
            self.assertEqual(len(self.new.store.followups()),3)
            self.assertEqual(len(self.new.store.reminders()),2)

    def test_actual_old_request_id_replay_cannot_create_restore_copy(self):
        self.seed();self.fill()
        with self.capture() as (writes,status):
            self.submit()
            self.b.expect("document.querySelector('#notice').textContent.includes('跟进已记录')&&"+
                          "document.querySelector('#followupReviewPending').hidden",
                          "ordinary old create did not receive actual durable receipt")
            [(_,payload)]=writes
            saved=self.old.store.followup_receipt(payload["request_id"])
            self.assertEqual(saved["followup"]["state"],"open")
            self.assertEqual(len(self.old.store.followups()),3)
            # An exact same-ID retry is still idempotent in the original
            # lifetime. No auto UI retry: the test issues explicit HTTP.
            self.assertEqual(self.api.request(ROUTE,payload),saved)
            self.assertEqual(len(self.old.store.followups()),3)
            self.switch(poll=False)
            error=None
            try:self.api.request(ROUTE,payload)
            except Exception as exc:error=str(exc)
            self.assertEqual(self.new.store.notification_snapshot(),self.initial,
                             "old same-ID POST replay created a new row in the restored service")
            self.assertIsNotNone(error)
            self.assertEqual(status,[200,200,400])
            self.assertEqual(writes[0][1],writes[2][1])
            self.assertEqual(writes[2][1]["epoch"],self.old._memory_create_epoch)
            self.poll()
            self.b.expect(f"!state.followups.some(r=>r.id==={json.dumps(payload['request_id'])})",
                          "previous workspace's created receipt was projected into new workspace")


if __name__=="__main__":
    private_display()
    names=("test_unseen_switch_before_create_rejects_and_retains_original_form",
           "test_late_digest_cannot_submit_after_new_scope_seen",
           "test_actual_old_request_id_replay_cannot_create_restore_copy")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(FollowupCreateEpoch(n) for n in names)).wasSuccessful())
