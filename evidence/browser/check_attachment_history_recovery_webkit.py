"""Ordinary three-file send while selected chat history is slow or unavailable.

Actual HTTP and SQLite in private WebKit. No model, no external device/data.
"""
from contextlib import contextmanager
import json
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer as Harness
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler
from test_attachment_typed_field import src


class AttachmentHistoryRecovery(TestCase):
    setUp = Harness.setUp
    held = DashboardPollWebKit.held
    choose = Harness.choose
    poll = Harness.poll
    pick = Harness.pick
    originals = tuple(src(f"合成{i}.txt",f"负责人：苔青\n批次位置：{i}".encode()) for i in range(1,4))
    question = "这三份附件的「负责人」是什么？"
    new_draft = "  还想问另一件事\n不要丢失原稿 "

    def siblings(self):
        a,b = [self.api.request(BASE+"/threads",{"title":"同名交接会话"})["id"] for _ in range(2)]
        for i in range(12):
            self.srv.assistant.store.append(a,"user",f"原会话第 {i+1} 条记录")
        self.srv.assistant.store.append(b,"user","其他同名会话原记录")
        self.poll()
        self.b.expect("state.threads.length===2","same-title history rows are not ready")
        return a,b

    @contextmanager
    def wire(self, a, *, first_error=False, unconfirmed=False):
        target = BASE+"/threads/"+a
        old_held, old_release, fresh_held, fresh_release = [Event() for _ in range(4)]
        reads,posts = [],[]
        original=Handler.reply
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                if handler.command=="GET" and handler.path==target:
                    reads.append(handler.path)
                    if len(reads)==1:
                        old_held.set()
                        if first_error:
                            status,body=503,{"error":"synthetic initial history outage"}
                        elif not old_release.wait(17):
                            raise AssertionError("original prepared history never released")
                    elif len(reads)==2:
                        fresh_held.set()
                        if not fresh_release.wait(17):
                            raise AssertionError("replacement prepared history never released")
                elif handler.command=="POST":
                    posts.append((handler.path,status))
                    if unconfirmed and handler.path.endswith("/files") and len(posts)==4:
                        # SQLite has already committed all three originals.
                        status,body=503,{"error":"synthetic lost last source receipt"}
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                yield reads,posts,old_held,old_release,fresh_held,fresh_release
            finally:
                old_release.set()
                fresh_release.set()

    def send_batch(self):
        self.pick(self.originals)
        self.b.act("$('prompt').value="+json.dumps(self.question)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('send').click()")
        self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')",
                      "real three-file task did not finish")

    def assert_batch(self,a,b,posts):
        links=self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
        self.assertEqual(len(links),1)
        task=links[0]["task_id"]
        path="/api/tasks/"+task
        self.assertEqual(posts,[(BASE+"/threads/"+a+"/attachment-batches",201)]+[(path+"/files",200)]*3)
        result=self.api.request(path)
        self.assertEqual(result["state"],"complete")
        self.assertEqual(result["result"]["mode"],"literal-fields")
        self.assertEqual(result["result"]["files"],[{"filename":n,"sha256":h} for n,_,h in self.originals])
        self.assertIn("苔青",result["result"]["text"])
        self.assertEqual(self.api.request(BASE+"/threads/"+b+"/task-links")["tasks"],[])
        self.assertEqual(len(self.srv.assistant.store.history(b)),1)

    def test_success_during_initial_read_recovers_latest_history_without_losing_next_draft(self):
        model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        a,b=self.siblings()
        with self.wire(a) as (reads,posts,old_held,old_release,fresh_held,fresh_release):
            self.choose(a)
            self.held(old_held)
            self.b.expect("$('messages').textContent.includes('读取历史记录')","initial history should still be outstanding")
            self.srv.assistant.store.append(a,"user","来自其他端的新历史")
            self.send_batch()
            self.b.act("$('prompt').value="+json.dumps(self.new_draft)+";$('prompt').focus();$('prompt').setSelectionRange(4,4)")
            self.held(fresh_held)
            old_release.set()
            self.b.spin(.2)
            fresh_release.set()
            self.b.expect("document.querySelectorAll('#messages .human').length===13&&$('messages').textContent.includes('原会话第 1 条记录')&&"
                          "$('messages').textContent.includes('来自其他端的新历史')&&$('prompt').value==="+json.dumps(self.new_draft)+
                          "&&document.activeElement===$('prompt')&&$('prompt').selectionStart===4",
                          "submitted originals but chat history is still absent, stale or displaced next draft")
            self.assertEqual(len(reads),2)
            self.assertEqual(len(self.srv.assistant.store.history(a)),13)
            self.assert_batch(a,b,posts)
        model.assert_not_called()

    def test_prior_failed_history_and_lost_source_receipt_recover_only_original_read(self):
        a,b=self.siblings()
        with self.wire(a,first_error=True,unconfirmed=True) as (reads,posts,old_held,_,fresh_held,fresh_release):
            self.choose(a)
            self.held(old_held)
            self.b.expect("$('messages').textContent.includes('未能读取会话记录')","initial history outage wasn't visible")
            self.send_batch()
            self.held(fresh_held)
            self.b.expect("$('prompt').value==="+json.dumps(self.question)+"&&$('prompt').readOnly&&!$('chatRetryFiles').hidden",
                          "lost source receipt must not clear or resend original batch")
            fresh_release.set()
            self.b.expect("document.querySelectorAll('#messages .human').length===12&&$('prompt').value==="+json.dumps(self.question)+
                          "&&$('prompt').readOnly&&!$('chatRetryFiles').hidden",
                          "history recovery changed original unconfirmed task state")
            self.choose(b)
            self.b.expect("$('messages').textContent.includes('其他同名会话原记录')&&!$('prompt').value","other same-title chat contaminated")
            self.assert_batch(a,b,posts)
            self.assertEqual(len(reads),2)

    def test_late_recovery_does_not_replace_other_same_title_history_or_draft(self):
        a,b=self.siblings()
        with self.wire(a) as (reads,posts,old_held,old_release,fresh_held,fresh_release):
            self.choose(a)
            self.held(old_held)
            self.send_batch()
            self.held(fresh_held)
            self.choose(b)
            self.b.expect("$('messages').textContent.includes('其他同名会话原记录')","sibling history must appear independently")
            self.b.act("$('prompt').value="+json.dumps(self.new_draft)+";$('prompt').focus();$('prompt').setSelectionRange(2,2)")
            old_release.set()
            fresh_release.set()
            self.b.spin(.4)
            self.b.expect("document.querySelectorAll('#messages .human').length===1&&$('messages').textContent.includes('其他同名会话原记录')&&"
                          "$('prompt').value==="+json.dumps(self.new_draft)+"&&document.activeElement===$('prompt')&&$('prompt').selectionStart===2",
                          "late original history escaped its exact thread or moved sibling cursor")
            self.assertEqual(len(reads),2)
            self.assert_batch(a,b,posts)
            self.choose(a)
            self.b.expect("document.querySelectorAll('#messages .human').length===12&&"
                          "document.querySelector('#linkedTaskList .inline-task-result')&&!$('prompt').value",
                          "explicitly returning to the owner conversation didn't show the saved history and only one task")
            self.assertEqual(len(reads),3)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="AttachmentHistoryRecovery",verbosity=2)
