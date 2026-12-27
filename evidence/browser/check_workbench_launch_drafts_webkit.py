"""Opening an ordinary Workbench destination preserves unsent chat work.

Actual WebKit new-view create signal, loopback HTTP, real local SQLite.
"""
from contextlib import closing
import json
import sqlite3
from threading import Event
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_inline_source_draft_webkit import target_window
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display


class WorkbenchLaunchDrafts(TestCase):
    setUp=Harness.setUp
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    create_batch=Harness.create_batch
    raw_a="  A 的未发附件说明\n继续核对 "
    raw_b="  B 的待办草稿\n尚未发送 "
    raw_new="  新会话的第一份未绑定原稿\n还没发送  "

    def stage(self,ident,raw,name):
        self.choose(ident)
        self.b.act("(()=>{const dt=new DataTransfer();dt.items.add(new File(['未提交原件'],"
                   +json.dumps(name)+"));$('prompt').value="+json.dumps(raw)+
                   ";$('prompt').dispatchEvent(new Event('input',{bubbles:true}));filePickerThread=active;"
                   "$('chatFilePicker').files=dt.files;$('chatFilePicker').dispatchEvent(new Event('change'));})()")
        self.b.expect("document.querySelectorAll('#chatFiles li').length===1","ordinary staged attachment")
        self.b.act("window.stagedFiles=window.stagedFiles||new Map();window.stagedFiles.set(active,chatFileDraft().files[0]);")

    def siblings(self,ids=None):
        a,b=ids or [self.api.request(BASE+"/threads",{"title":"同名会话"})["id"] for _ in range(2)]
        self.poll()
        self.stage(b,self.raw_b,"未发送乙.txt")
        self.stage(a,self.raw_a,"未发送甲.txt")
        return a,b

    def draft(self,ident,raw):
        self.b.expect("active==="+json.dumps(ident)+"&&$('prompt').value==="+json.dumps(raw)+
                      "&&chatFileDraft()?.files[0]===window.stagedFiles.get(active)",
                      "exact raw draft or browser File object changed")

    def handoff(self,selector,*,task=None):
        link="document.querySelector("+json.dumps(selector)+")"
        self.b.act("$('prompt').setSelectionRange(2,6);window.savedComposer=$('prompt');"+link+".focus()")
        self.b.expect("document.activeElement==="+link,"requested Workbench link not keyboard-focused")
        with target_window(self.b) as children:
            press_return(self.b.view)
            end=monotonic()+3
            while not children and monotonic()<end:self.b.spin(.03)
            if not children:
                self.b.expect("location.pathname==='/'&&!!document.querySelector('#mobileAssistantLink')",
                              "expected same-tab Workbench or independent view")
                self.b.act("document.querySelector('#mobileAssistantLink').click()")
                self.b.expect("location.pathname==='/assistant'&&state.ready&&window.testPoll",
                              "normal return-to-chat link did not restore the chat page")
                self.fail("Workbench launch navigated away and destroyed the original live composer")
            self.assertEqual(len(children),1)
            child=children[0]
            child.expect("location.pathname==='/'&&window.opener===null&&!!document.querySelector('#new')",
                         "separate local Workbench no-opener view didn't load")
            if task:
                child.expect("location.hash==="+json.dumps("#task="+task)+"&&selected==="+json.dumps(task),
                             "opened a different workbench task")
            self.b.expect("location.pathname==='/assistant'&&window.savedComposer===$('prompt')&&"
                          "$('prompt').selectionStart===2&&$('prompt').selectionEnd===6",
                          "source chat window/composer/selection replaced")
        self.b.expect("document.activeElement==="+link,"closing Workbench lost original link focus")

    def assert_storage(self,expected_tasks):
        with closing(sqlite3.connect(self.srv.workbench.db_path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workbench_tasks").fetchone(),(expected_tasks,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_messages").fetchone(),(0,))

    def test_global_workbench_keeps_new_unbound_and_two_existing_chat_drafts(self):
        a,b=self.siblings()
        self.b.act("$('newDraft').click()")
        self.b.expect("active===null","new unbound composer opened")
        self.b.act("$('prompt').value="+json.dumps(self.raw_new)+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as events:
            self.handoff(".headlinks a[href='/']")
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(self.raw_new),
                          "new unbound draft was lost through global Workbench")
            self.choose(b);self.draft(b,self.raw_b)
            self.choose(a);self.draft(a,self.raw_a)
            self.b.act("$('newDraft').click()")
            self.b.expect("active===null&&$('prompt').value==="+json.dumps(self.raw_new),"unbound return lost first draft")
            self.assertFalse(any(m=="POST" for m,_,_ in events))
        self.assert_storage(0)

    def test_new_attachment_task_preserves_both_same_title_composers(self):
        a,b=self.siblings()
        with self.observe() as events:
            self.handoff("#chatAttachmentTask")
            self.draft(a,self.raw_a)
            self.choose(b);self.draft(b,self.raw_b)
            self.choose(a);self.draft(a,self.raw_a)
            self.assertFalse(any(m=="POST" for m,_,_ in events))
        self.assert_storage(0)

    def test_unverified_inline_card_opens_exact_task_without_discarding_composer(self):
        a,b,task,items=self.create_batch()
        self.siblings((a,b))
        drop=Event();drop.set()
        scope='[data-inline-batch="'+task+'"]'
        selector=scope+' a[href="/#task='+task+'"]'
        with self.observe(task,drop=drop) as events:
            self.poll()
            self.b.expect("document.querySelector("+json.dumps(selector)+")?.textContent.includes('核对原任务')&&"
                          "!document.querySelector('#linkedTaskList .inline-task-result')",
                          "exact read outage didn't reach original read-only card")
            drop.clear()
            self.handoff(selector,task=task)
            self.draft(a,self.raw_a)
            self.choose(b);self.draft(b,self.raw_b)
            self.choose(a);self.draft(a,self.raw_a)
            self.assertFalse(any(m=="POST" for m,_,_ in events))
        self.assert_storage(1)

    def test_manually_linked_workbench_task_keeps_live_chat_drafts(self):
        a,b=self.siblings()
        task=self.api.request("/api/tasks",{"instruction":"合成待收件任务","expected":3})["batch_id"]
        self.api.request(BASE+"/threads/"+a+"/task-links",{"task_id":task},source_preview=True)
        self.poll()
        selector='#linkedTaskList a[href="/#task='+task+'"]'
        self.b.expect("document.querySelector("+json.dumps(selector)+")?.textContent.includes('查看任务')",
                      "real linked collecting task not visible in owner conversation")
        with self.observe() as events:
            self.handoff(selector,task=task)
            self.draft(a,self.raw_a)
            self.choose(b);self.draft(b,self.raw_b)
            self.choose(a);self.draft(a,self.raw_a)
            self.assertFalse(any(m=="POST" for m,_,_ in events))
        self.assert_storage(1)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="WorkbenchLaunchDrafts",verbosity=2)
