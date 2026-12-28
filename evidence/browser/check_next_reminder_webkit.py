"""Actual Web upcoming plans remain discoverable ahead of terminal history."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI as API
from assistant_desktop import AssistantAPI, BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd
from test_native_next_reminder import seed_next,durable_next,NEXT,LATER


class NextReminderWebKit(unittest.TestCase):
    def test_cold_pending_count_exact_next_time_and_read_only_updates(self):
        loopback_only_linux()
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            path=folder/"next.sqlite"
            history,upcoming=seed_next(path)
            initial=durable_next(path)
            srv=stack.enter_context(running_httpd(path))
            leaf=folder/"leaf.pem"
            subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=Disposable WebKit test","-keyout",str(folder/"key"),"-out",str(leaf)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            posts=[]
            real=API.handle
            def trace(api,method,route,payload=None):
                if api is srv.assistant and method=="POST": posts.append(route)
                return real(api,method,route,payload)
            stack.enter_context(patch.object(API,"handle",trace))
            browser=Browser(stack,leaf)
            url=f"http://127.0.0.1:{srv.server_port}/assistant"
            browser.navigate(url)
            browser.expect("state.ready&&state.reminders.length===19","ordinary complete plan list did not load")
            browser.act("$('reminderPanel').open=true;$('reminderPanel').scrollIntoView();")
            browser.expect("[...$('reminders').children].slice(0,4).every(x=>!x.textContent.includes('待触发')&&!x.textContent.includes('待提醒'))",
                           "terminal history not ordered first as expected")
            def check(count,due=None,tied=None):
                browser.expect(f"$('reminderCount').textContent.includes('{count} 待触发')",
                               "real summary count does not distinguish terminal history from upcoming plans")
                expected=f"待触发 {count} 条"
                browser.expect(f"$('reminderOverview').textContent.includes('{expected}')",
                               "visible summary has no pending count")
                if due:
                    utc=due.replace("T"," ")
                    browser.expect(f"$('reminderOverview').textContent.includes(localPlanClock({json.dumps(due)}))&&"
                                   f"$('reminderOverview').textContent.includes({json.dumps(utc)})&&"
                                   f"$('reminderOverview').textContent.includes('同刻 {tied} 条')",
                                   "next exact clock/tie count missing")
                else:
                    browser.expect("!$('reminderOverview').textContent.includes('最早计划')","zero active plans show a stale next clock")
                browser.expect("!!$('reminderOverview').getBoundingClientRect().height&&"
                               "$('reminderOverview').scrollWidth<=$('reminderOverview').clientWidth+1",
                               "summary is clipped at 390 logical pixels")
            check(3,NEXT,2)
            self.assertEqual(durable_next(path),initial)
            browser.act("const q=$('remText');q.value='未提交的合成提醒';q.focus();")
            external=AssistantAPI(srv.server_port)
            snap=external.request(BASE)
            for row in upcoming[:2]:
                # Deliberate synthetic second-client write; exclude from GUI post trace.
                result=external.request(BASE+"/reminders",{"id":row["id"],"cancel":True,"epoch":snap["memory_create_epoch"]})
                self.assertEqual(result["state"],"cancelled")
            self.assertEqual(len(posts),2);posts.clear()
            def poll():
                browser.act("window.nextPollDone=false;refresh().then(()=>window.nextPollDone=true,()=>window.nextPollDone=true)")
                browser.expect("window.nextPollDone===true","normal summary read did not settle")
            poll();check(1,LATER,1)
            browser.expect("$('remText').value==='未提交的合成提醒'&&document.activeElement===$('remText')","existing reminder draft/focus changed")
            reply=Handler.reply
            def malformed(handler,status,body,html=False):
                if handler.server is srv and handler.command=="GET" and handler.path==BASE:
                    body={**body,"reminders":[*body["reminders"],body["reminders"][-1]]}
                return reply(handler,status,body,html)
            def failed(handler,status,body,html=False):
                if handler.server is srv and handler.command=="GET" and handler.path==BASE:
                    return reply(handler,503,{"error":"synthetic outage"},html)
                return reply(handler,status,body,html)
            for fault in (malformed,failed):
                with patch.object(Handler,"reply",fault):
                    poll()
                    browser.expect("$('reminderOverview').textContent.includes('提醒状态待核对')&&"
                                   "!$('reminderOverview').textContent.includes('最早计划')",
                                   "ambiguous/failed read gave false next plan")
            poll();check(1,LATER,1)
            result=external.request(BASE+"/reminders",{"id":upcoming[-1]["id"],"cancel":True,"epoch":snap["memory_create_epoch"]})
            self.assertEqual(result["state"],"cancelled")
            self.assertEqual(len(posts),1);posts.clear()
            poll();check(0)
            browser.navigate(url)
            browser.expect("state.ready&&state.reminders.length===19","fresh current page did not load")
            browser.act("$('reminderPanel').open=true")
            check(0)
            self.assertEqual(posts,[])
            final=durable_next(path)
            self.assertEqual(final[0],initial[0]);self.assertEqual(final[2],initial[2])
            self.assertEqual({r[0] for r in final[1]}-{r[0] for r in initial[1]},{r["id"] for r in upcoming})


if __name__=="__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(NextReminderWebKit)).wasSuccessful())
