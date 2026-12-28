"""Current restored service's inert recurring count in the collapsed Web panel."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display

ROUTE=BASE+"/recurring"
A,B="a"*32,"b"*32


class RecurringResumeCueWebKit(unittest.TestCase):
    setUp=_Harness.setUp
    held=_Harness.held
    def test_restored_collapsed_cue_requires_explicit_single_start_and_unknown_on_failed_read(self):
        old=self.srv.assistant
        store=old.store
        moment=datetime.now(timezone.utc)
        rule_epoch=store.recurring_rules()["epoch"]
        for ident,day in ((A,None),(B,(moment.weekday()+1)%7)):
            store.recurring_change({"op":"create","epoch":rule_epoch,"id":ident,
                "text":"同名合成周期计划","zone":"UTC","minute":(moment+timedelta(hours=3)).strftime("%H:%M"),
                "weekday":day})
        store.recurring_change({"op":"stop","epoch":rule_epoch,"id":A,"revision":1})
        original=store.recurring_rules()
        self.assertEqual([r["active"] for r in original["rules"]],[False,True])
        path=Path(self.enterContext(TemporaryDirectory()))/"restore.sqlite"
        with store._lock,closing(sqlite3.connect(path)) as copy:
            store._db.backup(copy)
        clone=AssistantStore(str(path))
        self.addCleanup(clone.close)
        self.addCleanup(setattr,self.srv,"assistant",old)
        new=AssistantAPI(clone,actions=None,file_watch=None)
        self.assertNotEqual(new._memory_create_epoch,old._memory_create_epoch)
        self.assertNotEqual(clone.recurring_rules()["epoch"],rule_epoch)
        self.assertEqual([r["active"] for r in clone.recurring_rules()["rules"]],[False,False])
        self.srv.assistant=new
        writes=[]
        real=AssistantAPI.handle
        def handle(api,method,path,payload=None):
            if api in (old,new) and method=="POST":
                writes.append((api,path,dict(payload)))
            return real(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",handle):
            # Real fresh Web page loading the independent restored service.
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            self.b.expect("!$('recurringPanel').open&&$('rcOverview').textContent.includes('2 条未启用')&&"
                          "$('rcOverview').textContent.includes('不会触发')&&"
                          "$('rcOverview').getBoundingClientRect().width>0&&"
                          "$('recurringPanel').scrollWidth<=$('recurringPanel').clientWidth+1",
                          "collapsed real Web view did not surface the saved inert templates")
            self.assertEqual(writes,[])
            self.b.act("const e=$('prompt');e.value='尚未提交的合成草稿';e.dispatchEvent(new Event('input'));")
            # Real current overview failure must not retain a positive count.
            self.drop.set()
            self.b.act("window.testPoll()")
            self.b.expect("$('rcOverview').textContent.includes('待核对')&&!$('rcOverview').textContent.includes('2 条')",
                          "failed overview kept a purported current count")
            self.drop.clear()
            self.b.act("window.testPoll()")
            self.b.expect("$('rcOverview').textContent.includes('2 条未启用')","fresh current count not restored")
            self.b.act("$('recurringPanel').querySelector('summary').click()")
            self.b.expect("$('recurringPanel').open&&"
                          f"!!document.querySelector('#rcRules button[data-rc-id={B}]:not(:disabled)')&&"
                          "$('rcRules').querySelectorAll('button[data-rc-id]').length===2",
                          "only opening existing exact rule editor must be available")
            self.assertEqual(writes,[])
            self.b.act(f"document.querySelector('#rcRules button[data-rc-id={B}]').click()")
            self.b.expect("$('rcOverview').textContent.includes('1 条未启用')&&"
                          f"document.querySelector('#rcRules button[data-rc-id={B}]').textContent==='停用'&&"
                          "$('prompt').value==='尚未提交的合成草稿'",
                          "explicit one-rule enable not reflected in current overview")
            self.assertEqual(writes,[(new,ROUTE,{"op":"start","epoch":clone.recurring_rules()["epoch"],
                                                  "id":B,"revision":1})])
        rows=clone.recurring_rules()["rules"]
        self.assertEqual([(r["id"],r["revision"],r["active"],r["last_day"]) for r in rows],
                         [(A,2,False,None),(B,2,True,None)])
        self.assertEqual(store.recurring_rules(),original)
        self.assertEqual(clone.reminders(),[])
        self.assertEqual(clone.alerts(),[])
        self.assertEqual(store.reminders(),[])
        self.assertEqual(store.alerts(),[])


if __name__=="__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(RecurringResumeCueWebKit)).wasSuccessful())
