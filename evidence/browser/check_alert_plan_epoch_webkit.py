"""A due notification cannot confirm a source in a different restored service.

Actual private WebKitGTK and ordinary loopback, with one real copied SQLite
fixture. No user data, model, mutation or fake response during navigation.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.check_followup_completion_plan_webkit import FollowupCompletionPlan as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_task_link_receipt_webkit import press_return


class AlertPlanEpoch(unittest.TestCase):
    setUp = fixture.setUp
    poll = fixture.poll
    held = fixture.held

    def seed(self):
        self.old = self.srv.assistant
        now = datetime.now(timezone.utc)
        due = (now + timedelta(days=2)).isoformat()
        standalone = self.api.request(BASE + "/reminders", {"text":"合成同名计划","due_at":due})
        followup = self.api.request(BASE + "/followups",{"text":"合成同名计划","next_step":"检查合成记录","due_at":due})
        self.old.store.tick(now + timedelta(days=3))
        self.targets = {"reminder":standalone["id"],"followup":followup["id"]}
        alerts = self.old.store.alerts()
        self.notices = {
            "reminder": next(r for r in alerts if r["reminder_id"]==standalone["id"]),
            "followup": next(r for r in alerts if r["reminder_id"]==followup["reminder_id"]),
        }
        self.assertEqual(len(alerts),2)
        path = Path(self.enterContext(TemporaryDirectory())) / "snapshot-copy.sqlite"
        with self.old.store._lock, closing(sqlite3.connect(path)) as copied:
            self.old.store._db.backup(copied)
        clone = AssistantStore(str(path))
        self.addCleanup(clone.close)
        self.addCleanup(setattr,self.srv,"assistant",self.old)
        self.new = AssistantAPI(clone,actions=None,file_watch=None)
        self.before = self.old.store.notification_snapshot()
        self.assertEqual(self.new.store.notification_snapshot(),self.before)
        self.assertNotEqual(self.old._memory_create_epoch,self.new._memory_create_epoch)
        self.poll()
        self.b.expect("state.alerts.length===2","both real due notices not loaded")
        self.b.act("""document.querySelector('#alertPanel').open=true;
          const editor=document.querySelector('#prompt');editor.value='Synthetic unsent draft';
          editor.dispatchEvent(new Event('input',{bubbles:true}));
          window.planJumpDone=0;
          {const run=openAlertRecord;openAlertRecord=async(...args)=>{
            try{await run(...args)}finally{++window.planJumpDone}}}""")

    def button(self,kind):
        ident=json.dumps(self.notices[kind]["id"])
        label=json.dumps("查看提醒计划" if kind=="reminder" else "查看跟进")
        return ("[...([...document.querySelectorAll('#alerts li.record')]"
                f"[state.alerts.findIndex(r=>r.id==={ident})]?.querySelectorAll('button')??[])]"
                f".find(b=>b.textContent==={label})")

    def reset(self,kind):
        focus=self.button(kind)
        self.b.act(f"document.querySelector('#{kind}Panel').open=false;"
                   f"window.exactAlertSource={focus};window.exactAlertSource.focus()")
        self.b.expect("document.activeElement===window.exactAlertSource",
                      "selected source button missing or lost focus")

    def activate(self,kind):
        self.reset(kind)
        press_return(self.b.view)

    def expected_target(self,kind):
        return f"document.querySelector('#{kind}s li[data-{kind}-id={json.dumps(self.targets[kind])}]')"

    def refused(self,kind,n):
        self.b.expect(f"window.planJumpDone==={n}","actual source request not settled")
        try:
            self.b.expect(f"!document.querySelector('#{kind}Panel').open&&"
                          "document.querySelector('#prompt').value==='Synthetic unsent draft'&&"
                          "document.querySelector('#notice').textContent.includes('未打开')",
                          "source from another service was incorrectly presented as verified")
        except AssertionError:
            # Independently verify the actual incorrect outcome, not just a
            # timeout waiting for the intended refusal.
            self.b.expect(f"document.querySelector('#{kind}Panel').open&&"
                          f"document.activeElement==={self.expected_target(kind)}&&"
                          "document.querySelector('#notice').textContent.includes('仍未读')",
                          "source refusal did not complete, but wrong navigation was not demonstrated")
            self.fail("restored service's exact same ID was opened and reported as confirmed")
        self.b.expect("document.activeElement===window.exactAlertSource",
                      "refused source stole focus")

    def accepted(self,kind,n):
        self.b.expect(f"window.planJumpDone==={n}&&document.querySelector('#{kind}Panel').open&&"
                      f"document.activeElement==={self.expected_target(kind)}&&"
                      "document.querySelector('#prompt').value==='Synthetic unsent draft'&&"
                      "document.querySelector('#notice').textContent.includes('仍未读')",
                      "current-service exact unread source did not open")

    @contextmanager
    def monitor(self):
        reads,posts=[],[]
        original=AssistantAPI.handle
        def handle(api,method,path,payload=None):
            if api in (self.old,self.new):
                if method=="POST":
                    posts.append(path)
                elif path==BASE:
                    reads.append(api._memory_create_epoch)
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            yield reads,posts
        self.assertEqual(posts,[])
        self.assertEqual(self.old.store.notification_snapshot(),self.before)
        self.assertEqual(self.new.store.notification_snapshot(),self.before)
        self.assertEqual(self.turns,[])

    def test_unobserved_replacement_get_cannot_confirm_old_source(self):
        self.seed()
        with self.monitor() as (reads,posts):
            self.activate("reminder")
            self.accepted("reminder",1)
            self.assertEqual(reads,[self.old._memory_create_epoch])
            # Browser still has the old service's actual rendered cards.
            self.srv.assistant=self.new
            for n,kind in enumerate(("reminder","followup"),2):
                self.activate(kind)
                self.refused(kind,n)
                self.assertEqual(reads[-1],self.new._memory_create_epoch)
            self.assertEqual(reads,[self.old._memory_create_epoch,self.new._memory_create_epoch,
                                   self.new._memory_create_epoch])

    def test_detached_old_card_does_not_bind_same_id_in_new_service(self):
        self.seed()
        with self.monitor() as (reads,posts):
            old_buttons = [self.button(kind) for kind in ("reminder","followup")]
            self.b.act(f"window.retiredSource=[{','.join(old_buttons)}]")
            self.srv.assistant=self.new
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}&&"
                          "window.retiredSource.every(b=>!b.isConnected)","replacement cards did not replace old epoch")
            for i,kind in enumerate(("reminder","followup")):
                self.reset(kind)
                count=len(reads)
                self.b.act(f"window.retiredSource[{i}].click()")
                self.refused(kind,i+1)
                self.assertEqual(len(reads),count,"detached old source started a new service read")
            self.activate("followup")
            self.accepted("followup",3)
            self.assertEqual(reads[-1],self.new._memory_create_epoch)

    def test_old_card_remains_retired_after_observed_a_b_a_epoch(self):
        self.seed()
        with self.monitor() as (reads,posts):
            self.b.act(f"window.retiredSource=[{self.button('followup')}]")
            self.srv.assistant=self.new
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.new._memory_create_epoch)}&&"
                          "!window.retiredSource[0].isConnected","replacement not observed")
            self.srv.assistant=self.old
            self.poll()
            self.b.expect(f"state.memory_create_epoch==={json.dumps(self.old._memory_create_epoch)}&&"
                          "!window.retiredSource[0].isConnected","original ID returned after another service")
            self.reset("followup")
            count=len(reads)
            self.b.act("window.retiredSource[0].click()")
            self.refused("followup",1)
            self.assertEqual(len(reads),count)
            self.activate("followup")
            self.accepted("followup",2)
            self.assertEqual(reads[-1],self.old._memory_create_epoch)


if __name__=="__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(AlertPlanEpoch)).wasSuccessful())
