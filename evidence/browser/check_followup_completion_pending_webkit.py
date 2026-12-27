"""An early, accurate read of an OPEN follow-up does not prove the POST failed."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import socket
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_followup_completion_plan_webkit import FollowupCompletionPlan, FOLLOWUPS
from evidence.browser.measure_offline_first_turn_webkit import private_display
from assistant_api import AssistantAPI
from server import Handler


class PendingCompletion(FollowupCompletionPlan):
    def setup_cards(self):
        due=(datetime.now(timezone.utc)+timedelta(days=3)).isoformat()
        target,sibling=[self.api.request(FOLLOWUPS,{"text":"同标题合成回访","next_step":"核对","due_at":due}) for _ in range(2)]
        self.poll()
        self.b.act("document.querySelector('#followupPanel').open=true;document.querySelector('#reminderPanel').open=true;"
                   "window.confirms=0;window.confirm=()=>{window.confirms++;return true}")
        return target,sibling

    @contextmanager
    def observed(self, target, *, precommit=False):
        entered,release,finished=Event(),Event(),Event()
        posts,reads=[],[]
        store=self.srv.assistant.store
        original=store.complete_followup
        def complete(ident):
            posts.append(ident)
            if precommit and ident==target["id"] and posts.count(ident)==1:
                entered.set()
                if not release.wait(23):
                    raise AssertionError("held ordinary completion was not released")
            row=original(ident)
            if ident==target["id"]:finished.set()
            return row
        original_reply=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="GET" and handler.path==BASE:
                    reads.append(status)
                if (not precommit and handler.command=="POST" and handler.path==FOLLOWUPS
                        and status==200 and body.get("id")==target["id"]):
                    handler.connection.shutdown(socket.SHUT_RDWR)
                    handler.close_connection=True
                    return
            return original_reply(handler,status,body,html)
        with patch.object(store,"complete_followup",complete),patch.object(Handler,"reply",reply):
            try:
                yield entered,release,finished,posts,reads
            finally:
                release.set()

    def test_open_read_before_first_commit_cannot_reenable_completion(self):
        f,sibling=self.setup_cards()
        button=self.button("followup",f["id"],"标为完成")
        check=self.button("followup",f["id"],"核对完成状态")
        other=self.button("followup",sibling["id"],"标为完成")
        plan=self.button("reminder",f["reminder_id"],"撤回提醒")
        with self.observed(f,precommit=True) as (entered,release,finished,posts,reads):
            self.b.act(f"window.oldComplete={button};window.oldComplete.click()")
            self.held(entered)
            # Let the shipped eight-second AbortController expire; neither the
            # ordinary request nor its independent SQLite verification is mocked.
            self.b.spin(.55)
            self.b.expect(f"!!{check}","timed-out completion did not offer read-only verification")
            self.assertEqual(self.srv.assistant.store.followup_receipt(f["id"])["followup"]["state"],"open")
            self.b.act(f"{check}.click()")
            self.b.expect("!pending.has('followups:'+%s)"%json.dumps(f["id"]),"explicit verification did not finish")
            self.assertEqual(reads,[200])
            # The old build offers a second, live Mark complete at this point.
            self.b.act(f"({button})?.click(); window.oldComplete.click()")
            self.b.spin(.15)
            self.assertEqual(posts,[f["id"]],"open read overtook the original request and rearmed a second completion")
            self.b.expect(f"!!{check}&&!{button}&&!{plan}&&!!{other}&&window.confirms===1",
                          "read-only lock did not remain limited to its follow-up and linked plan")
            release.set()
            self.held(finished)
            self.assertEqual(self.srv.assistant.store.followup_receipt(f["id"])["reminder"]["state"],"cancelled")
            self.b.act(f"{check}.click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('已核对：跟进已完成')",
                          "actual terminal follow-up could not be verified by reading")
            self.assertEqual(posts,[f["id"]])
            self.assertEqual(reads,[200,200])
            self.assertEqual(self.srv.assistant.store.followup_receipt(sibling["id"])["followup"]["state"],"open")

    def test_passive_done_must_not_remove_only_explicit_receipt_check(self):
        f,sibling=self.setup_cards()
        button=self.button("followup",f["id"],"标为完成")
        check=self.button("followup",f["id"],"核对完成状态")
        other=self.button("followup",sibling["id"],"标为完成")
        with self.observed(f) as (_,__,finished,posts,reads):
            self.b.act(f"{button}.click()")
            self.held(finished)
            self.b.expect(f"!!{check}","lost completion was not flagged")
            self.poll()
            self.b.expect(f"!!{check}&&!{button}&&!!{other}", "passive terminal observation stranded the exact receipt check")
            self.b.act(f"{check}.click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('已核对：跟进已完成')",
                          "explicit terminal read did not settle the unknown completion")
            self.b.expect(f"!{check}&&!{button}&&!!{other}", "original terminal action or sibling controls incorrect")
            self.assertEqual((posts,reads),([f["id"]],[200,200]))

    def test_identical_persisted_row_after_service_replacement_is_not_an_original_receipt(self):
        f,sibling=self.setup_cards()
        button=self.button("followup",f["id"],"标为完成")
        check=self.button("followup",f["id"],"核对完成状态")
        card=self.card("followup",f["id"])
        other=self.button("followup",sibling["id"],"标为完成")
        with self.observed(f) as (_,__,finished,posts,reads):
            self.b.act(f"{button}.click()")
            self.held(finished)
            self.b.expect(f"!!{check}","dropped receipt did not enter review")
            self.b.act(f"window.originalCheck={check}")
            old=self.srv.assistant
            self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
            self.assertNotEqual(self.srv.assistant._memory_create_epoch,old._memory_create_epoch)
            self.poll()
            self.b.expect(f"{card}?.textContent.includes('本机服务已变化')&&!{button}&&!{check}&&!!{other}",
                          "new epoch rebound the exact persisted row to the original completion")
            self.b.act("window.originalCheck.click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('本机服务已变化')",
                          "stale check silently settled against the replacement")
            self.assertEqual((posts,reads),([f["id"]],[200]))
            self.assertEqual(self.srv.assistant.store.followup_receipt(f["id"])["followup"]["state"],"done")


if __name__=="__main__":
    private_display()
    names=("test_open_read_before_first_commit_cannot_reenable_completion",
           "test_passive_done_must_not_remove_only_explicit_receipt_check",
           "test_identical_persisted_row_after_service_replacement_is_not_an_original_receipt")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(PendingCompletion(n) for n in names)).wasSuccessful())
