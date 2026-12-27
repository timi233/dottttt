"""Ordinary creation of approval drafts and local file previews across restore."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import socket
import unittest
from unittest.mock import patch

from approved_action import MarkdownActions
from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_create_review_receipt_webkit import ReviewCreation
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ReviewCreateEpoch(ReviewCreation):
    def copy(self):
        old=self.srv.assistant
        folder=Path(self.enterContext(TemporaryDirectory()))
        db=folder/"replacement.sqlite"
        with old.store._lock,closing(sqlite3.connect(db)) as copied:
            old.store._db.backup(copied)
        store,actions=AssistantStore(str(db)),MarkdownActions(str(db))
        self.addCleanup(store.close)
        self.addCleanup(actions.close)
        self.addCleanup(setattr,self.srv,"assistant",old)
        self.old,self.new=old,AssistantAPI(store,actions=actions,file_watch=None)
        self.assertNotEqual(old._memory_create_epoch,self.new._memory_create_epoch)

    def rows(self,api,area):
        return api.actions.list() if area=="actions" else api.store.drafts()

    def poll(self):
        self.b.act("window.reviewPollDone=false;Promise.resolve(window.testPoll()).then(()=>window.reviewPollDone=true)")
        self.b.expect("window.reviewPollDone===true","ordinary overview did not finish")

    def scenario_create(self,area):
        route=BASE+"/"+area
        prefix="action" if area=="actions" else "draft"
        fields,selector=self.prepare(area)
        self.copy()
        writes,status=[],[]
        original,reply=AssistantAPI.handle,Handler.reply
        def handle(api,method,path,payload=None):
            if api in (self.old,self.new) and method=="POST" and path==route:
                writes.append(dict(payload))
            return original(api,method,path,payload)
        def witness(handler,code,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and handler.path==route:
                status.append(code)
            return reply(handler,code,body,html)
        with patch.object(AssistantAPI,"handle",handle),patch.object(Handler,"reply",witness):
            self.srv.assistant=self.new
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect(f"!document.querySelector({json.dumps(selector)}).disabled&&"+
                          f"document.querySelector('#notice').textContent!==''","old submission did not settle")
            self.assertEqual(self.rows(self.old,area),[])
            self.assertEqual(self.rows(self.new,area),[],"stale create actually inserted a pending approval in replacement")
            self.assertEqual(status,[400])
            self.assertEqual(writes[0]["epoch"],self.old._memory_create_epoch)
            self.expect_fields(fields,"old scope lost original editor")
            self.poll()
            self.b.act(f"document.querySelector('#{prefix}ReviewCheck').click()")
            self.b.expect(f"document.querySelector('#{prefix}ReviewStatus').textContent.includes('本机服务已变化')",
                          "new service was allowed to reconcile old pending scope")
            # Different, explicitly requested new create remains allowed.
            self.b.act(f"window.confirm=()=>true;document.querySelector('#{prefix}ReviewForget').click()")
            self.b.expect(f"document.querySelector('#{prefix}ReviewPending').hidden","explicit discard did not retire old pointer")
            self.poll();self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect(f"document.querySelector('#{prefix}ReviewPending').hidden&&"+
                          f"state.{area}.length===1&&state.{area}[0].state==='pending'","explicit new workspace create failed")
            self.assertEqual(status,[400,200])
            self.assertNotEqual(writes[0]["request_id"],writes[1]["request_id"])
            self.assertEqual(writes[1]["epoch"],self.new._memory_create_epoch)
            self.assertEqual(len(self.rows(self.new,area)),1)
            self.assertFalse(self.old.actions.root.exists())
            self.assertFalse(self.new.actions.root.exists())

    def test_stale_file_preview_create_does_not_insert_wrong_workspace(self):
        self.scenario_create("actions")

    def test_stale_draft_create_does_not_insert_wrong_workspace(self):
        self.scenario_create("drafts")

    def test_wrong_service_missing_read_does_not_rearm_old_same_id_preview(self):
        area,prefix,route="actions","action",BASE+"/actions"
        fields,selector=self.prepare(area);self.copy()
        writes,reads=[],[]
        reply=Handler.reply
        def lose(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==route and status==200:
                    writes.append(body)
                    if len(writes)==1:
                        handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(route+"/"):
                    reads.append((handler.path,status))
            return reply(handler,status,body,html)
        with patch.object(Handler,"reply",lose):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认')",
                          "actual lost preview not flagged")
            [saved]=writes
            self.assertEqual(self.rows(self.old,area),[saved])
            self.assertEqual(self.rows(self.new,area),[])
            self.srv.assistant=self.new
            self.b.act("document.querySelector('#actionReviewCheck').click()")
            self.b.expect("!document.querySelector('#actionReviewCheck').disabled&&"+
                          "(document.querySelector('#actionReviewStatus').textContent.includes('未核实')||"+
                          "document.querySelector('#actionReviewStatus').textContent.includes('本机服务已变化'))",
                          "replacement's exact lookup did not settle")
            self.b.act(f"window.confirmCount=0;window.confirm=()=>{{++window.confirmCount;return true}};"
                       f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect(f"!document.querySelector({json.dumps(selector)}).disabled&&"+
                          "document.querySelector('#notice').textContent!==''","old same-ID resumption did not settle")
            self.assertEqual(self.rows(self.new,area),[],"wrong-service missing read rearmed same-ID preview create")
            self.assertEqual(len(writes),1)
            self.b.expect("window.confirmCount===0&&"+
                          "document.querySelector('#actionReviewPending:not([hidden])')",
                          "unproven other-service lookup offered same-ID continuation")
            self.assertEqual(reads,[(route+"/"+saved["id"]+"/epoch/"+self.old._memory_create_epoch,400)])
            self.assertFalse(self.old.actions.root.exists())
            self.assertFalse(self.new.actions.root.exists())

    def test_restored_terminal_draft_does_not_confirm_old_unknown_create(self):
        area,route="drafts",BASE+"/drafts"
        _,selector=self.prepare(area)
        saved,reads=[],[]
        reply=Handler.reply
        def lose(handler,status,body,html=False):
            if handler.server is self.srv:
                if handler.command=="POST" and handler.path==route and status==200 and body.get("state")=="pending":
                    saved.append(body)
                    handler.connection.shutdown(socket.SHUT_RDWR);handler.close_connection=True;return
                if handler.command=="GET" and handler.path.startswith(route+"/"):
                    reads.append((handler.path,status))
            return reply(handler,status,body,html)
        with patch.object(Handler,"reply",lose):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认')",
                          "actual lost draft not flagged")
            [row]=saved;self.copy()
            self.srv.assistant=self.new
            self.api.request(route,{"id":row["id"],"approve":False})
            self.assertEqual(self.rows(self.old,area)[0]["state"],"pending")
            self.assertEqual(self.rows(self.new,area)[0]["state"],"rejected")
            self.b.act("document.querySelector('#draftReviewCheck').click()")
            self.b.expect("!document.querySelector('#draftReviewCheck').disabled&&"+
                          "document.querySelector('#draftReviewPending:not([hidden])')&&"+
                          "createdReviews.drafts.size===0",
                          "replacement terminal row wrongly confirmed old draft creation")
            self.assertEqual(reads,[(route+"/"+row["id"]+"/epoch/"+self.old._memory_create_epoch,400)])


if __name__=="__main__":
    private_display()
    names=("test_stale_file_preview_create_does_not_insert_wrong_workspace",
           "test_stale_draft_create_does_not_insert_wrong_workspace",
           "test_wrong_service_missing_read_does_not_rearm_old_same_id_preview",
           "test_restored_terminal_draft_does_not_confirm_old_unknown_create")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(ReviewCreateEpoch(n) for n in names)).wasSuccessful())
