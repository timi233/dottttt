"""Actual ordinary Web follow-up status uses the linked plan, never its caption."""
from contextlib import closing
from pathlib import Path
import sqlite3
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_native_followup_plan_status import TITLE, STEP, FUTURE, PAST


class FollowupPlanStatusWebKit(unittest.TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def poll(self):
        self.b.act("window.statusPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.statusPollDone=true)")
        self.b.expect("window.statusPollDone===true","actual overview not returned")

    @staticmethod
    def card(item):
        return f"document.querySelector('#followups li[data-followup-id={json.dumps(item['id'])}]')"

    def check(self,item,status):
        card=self.card(item)
        self.b.expect(f"!!{card}&&{card}.textContent.includes('关联提醒：{status}')",
                      f"exact linked state {status} missing from actual visible follow-up card")
        if item["due_at"] is not None:
            self.b.expect(f"{card}.textContent.includes('{item['due_at'][:10]}')&&{card}.textContent.includes('UTC：')",
                          "full original plan clock missing")
        self.b.expect(f"{card}.scrollWidth<={card}.clientWidth+1", "follow-up clock overflows narrow card")

    def test_second_client_cancel_cold_revisit_outage_and_same_id_restore(self):
        old=self.srv.assistant
        store=old.store
        a,b,c,d = [self.api.request(BASE+"/followups",{**{"text":TITLE,"next_step":STEP},
                              **({"due_at":due} if due is not None else {})}) for due in (FUTURE,FUTURE,PAST,None)]
        path=Path(self.enterContext(TemporaryDirectory()))/"restored.sqlite"
        with store._lock, closing(sqlite3.connect(path)) as copy:
            store._db.backup(copy)
        posts=[]
        real=AssistantAPI.handle
        def trace(api,method,path,payload=None):
            if method=="POST":
                posts.append((path,dict(payload)))
            return real(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",trace):
            self.poll()
            self.b.act("document.querySelector('#followupPanel').open=true;const e=$('prompt');e.value='尚未提交的草稿';e.dispatchEvent(new Event('input'));")
            self.b.expect(f"!!{self.card(a)}&&!!{self.card(b)}&&!!{self.card(c)}&&!!{self.card(d)}",
                          "all exact follow-up cards from real HTTP")
            epoch=old._memory_create_epoch
            receipt=self.api.request(BASE+"/reminders",{"id":b["reminder_id"],"cancel":True,"epoch":epoch})
            self.assertEqual(receipt["state"],"cancelled")
            self.poll()
            # Red base renders the identical title, next step and time but no
            # indication of the real difference in whether a plan will fire.
            for item,status in zip((a,b,c,d),("待触发","已撤回","已触发","未设置提醒")):
                self.check(item,status)
            self.b.expect(f"{self.card(b)}.textContent.includes('不会触发')&&$('prompt').value==='尚未提交的草稿'",
                          "current cancellation diverged or draft was disturbed")
            self.drop.set()
            self.poll()
            self.b.expect(f"{self.card(b)}.textContent.includes('关联提醒：状态待核对')&&!{self.card(b)}.textContent.includes('关联提醒：已撤回')",
                          "failed read retained a purported current state")
            self.drop.clear()
            self.poll()
            self.check(b,"已撤回")
            reply=Handler.reply
            def duplicate(handler,status,body,html=False):
                if handler.server is self.srv and handler.command=="GET" and handler.path==BASE:
                    matching=next(row for row in body["reminders"] if row["id"]==b["reminder_id"])
                    body={**body,"reminders":[*body["reminders"],matching]}
                return reply(handler,status,body,html)
            with patch.object(Handler,"reply",duplicate):
                self.poll()
                self.check(b,"状态待核对")
                self.check(a,"待触发")
            self.poll()
            self.check(b,"已撤回")
            # A fresh page still knows the exact durable plan and state.
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.act("document.querySelector('#followupPanel').open=true")
            self.check(a,"待触发");self.check(b,"已撤回");self.check(c,"已触发")
            clone=AssistantStore(path)
            self.addCleanup(clone.close)
            self.addCleanup(setattr,self.srv,"assistant",old)
            replacement=AssistantAPI(clone,actions=None,file_watch=None)
            self.assertNotEqual(epoch,replacement._memory_create_epoch)
            self.srv.assistant=replacement
            self.poll()
            self.check(a,"待触发");self.check(b,"待触发");self.check(c,"已触发")
            self.srv.assistant=old
            self.poll()
            self.check(b,"已撤回")
        self.assertEqual(posts,[(BASE+"/reminders",{"id":b["reminder_id"],"cancel":True,"epoch":epoch})])
        self.assertEqual(store.followup_receipt(b["id"])["reminder"]["state"],"cancelled")
        self.assertEqual(clone.followup_receipt(b["id"])["reminder"]["state"],"scheduled")
        self.assertEqual(len(store.reminders()),3)
        self.assertEqual([r["reminder_id"] for r in store.alerts()],[c["reminder_id"]])
        self.assertTrue(all(row["state"]=="open" for row in store.followups()))


if __name__=="__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(FollowupPlanStatusWebKit)).wasSuccessful())
