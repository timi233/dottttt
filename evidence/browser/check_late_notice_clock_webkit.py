"""Real ordinary Web cold startup: exact planned vs persisted record instants."""
from contextlib import ExitStack
from datetime import datetime, timezone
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
from test_task_alerts import running_httpd,TaskAlertsTests
from test_native_late_notice_clock import seed,durable,EARLY,LATE,CREATED


class LateNoticeClockWebKit(unittest.TestCase):
    def test_cold_actual_tick_and_no_duplicate_or_fake_delivery(self):
        loopback_only_linux()
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            path=folder/"cold.sqlite"
            a,b,c,previous=seed(path)
            self.assertEqual(durable(path)[0],[(a["id"],EARLY,EARLY,"unread")])
            before=datetime.now(timezone.utc)
            srv=stack.enter_context(running_httpd(path))
            leaf=folder/"leaf.pem"
            subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=Disposable WebKit test","-keyout",str(folder/"key"),"-out",str(leaf)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            posts=[]
            real=API.handle
            def trace(api,method,route,payload=None):
                if api is srv.assistant and method=="POST":posts.append(route)
                return real(api,method,route,payload)
            stack.enter_context(patch.object(API,"handle",trace))
            browser=Browser(stack,leaf)
            url=f"http://127.0.0.1:{srv.server_port}/assistant"
            browser.navigate(url)
            browser.expect("document.querySelector('#alertCount').textContent==='(2)'","two genuine due records")
            api=AssistantAPI(srv.server_port)
            snap=api.request(BASE)
            late,=[row for row in snap["alerts"] if row["reminder_id"]==b["id"]]
            self.assertEqual(next(row for row in snap["alerts"] if row["reminder_id"]==a["id"]),previous)
            self.assertGreaterEqual(datetime.fromisoformat(late["created_at"]),before)
            self.assertLessEqual(datetime.fromisoformat(late["created_at"]),datetime.now(timezone.utc))
            self.assertEqual(late["due_at"],LATE)
            def card(row):
                return "[...document.querySelectorAll('#alerts li.record')]" + \
                    f"[state.alerts.findIndex(r=>r.id==={json.dumps(row['id'])})]"
            def check(row,status):
                src=card(row)
                browser.expect(f"{src}?.textContent.includes('通知记录：{status}')&&"
                               f"{src}?.textContent.includes('原计划时间（本机）：')&&"
                               f"{src}?.textContent.includes('通知记录时间（本机）：')&&"
                               f"{src}?.textContent.includes('{row['due_at'][:10]}')&&"
                               f"{src}?.textContent.includes('{row['created_at'][:10]}')&&"
                               f"{src}?.textContent.includes('不代表送达、已读或事项完成')",
                               "real card lacks exact planned vs actual local notice record")
                browser.expect(f"{src}.scrollWidth<={src}.clientWidth+1","notice clock overflows narrow Web card")
            check(previous,"与原计划同一时刻");check(late,"晚于原计划")
            browser.act("const e=$('prompt');e.value='未提交的合成草稿';e.dispatchEvent(new Event('input'));")
            reply=Handler.reply
            def corrupt(handler,status,body,html=False):
                if handler.server is srv and handler.command=="GET" and handler.path==BASE:
                    body={**body,"alerts":[{**row,"created_at":CREATED}
                         if row.get("id")==late["id"] else row for row in body["alerts"]]}
                return reply(handler,status,body,html)
            def poll():
                browser.act("window.noticePollDone=false;refresh().then(()=>window.noticePollDone=true)")
                browser.expect("window.noticePollDone===true","ordinary actual refresh did not complete")
            with patch.object(Handler,"reply",corrupt):
                poll()
                browser.expect(f"{card(late)}?.textContent.includes('提醒时间待核对')&&"
                               f"!{card(late)}?.textContent.includes('通知记录：晚于原计划')",
                               "impossible recorded time claimed as late")
                check(previous,"与原计划同一时刻")
            def missing(handler,status,body,html=False):
                if handler.server is srv and handler.command=="GET" and handler.path==BASE:
                    body={**body,"reminders":[row for row in body["reminders"] if row["id"]!=b["id"]]}
                return reply(handler,status,body,html)
            with patch.object(Handler,"reply",missing):
                poll()
                browser.expect(f"{card(late)}?.textContent.includes('提醒时间待核对')&&"
                               f"!{card(late)}?.textContent.includes('通知记录：晚于原计划')",
                               "same-caption other plan substituted for missing original")
                check(previous,"与原计划同一时刻")
            poll()
            check(late,"晚于原计划")
            browser.expect("$('prompt').value==='未提交的合成草稿'","draft changed while reading notices")
            browser.navigate(url)
            check(previous,"与原计划同一时刻");check(late,"晚于原计划")
            self.assertEqual(posts,[])
            self.assertEqual(durable(path)[0],[(a["id"],EARLY,EARLY,"unread"),
                                             (b["id"],LATE,late["created_at"],"unread")])
            self.assertEqual(durable(path)[2],[(c["id"],)])
            self.assertEqual(set(row["state"] for row in api.request(BASE)["reminders"]),{"fired","cancelled"})
            # An actual completed Workbench task is not a scheduled reminder.
            # Preserve its original result link and do not label its clock
            # as a planned/late delivery. Separate synthetic fixture client.
            fixture=TaskAlertsTests()
            task=fixture.new_task(srv.server_port,label="合成非提醒任务")
            fixture.upload(srv.server_port,task)
            fixture.outcome(srv.server_port,task,"complete")
            poll()
            task_card=f"document.querySelector('#alerts a[href=\"/#task={task}\"]')?.closest('li')"
            browser.expect(f"!!{task_card}&&{task_card}.querySelector('time')&&"
                           f"!{task_card}.textContent.includes('通知记录：')&&"
                           f"!{task_card}.textContent.includes('原计划时间')",
                           "ordinary task completion was mislabeled as a due reminder")
            self.assertEqual(posts,[])
            self.assertEqual(len(durable(path)[0]),2)


if __name__=="__main__":
    private_display()
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(LateNoticeClockWebKit)).wasSuccessful())
