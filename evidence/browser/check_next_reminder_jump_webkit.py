"""Ordinary overview must lead to the actual upcoming plan, not terminal history."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import subprocess
import unittest

from assistant_api import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_native_next_reminder import durable_next, seed_next
from test_task_alerts import running_httpd


class UpcomingReminderNavigation(unittest.TestCase):
    def test_long_history_to_same_instant_plan_no_action(self):
        private_display()
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            db = folder / "synthetic.sqlite"
            _, upcoming = seed_next(db)  # 16 terminal rows, 2 tied scheduled, 1 later.
            before = durable_next(db)
            server = stack.enter_context(running_httpd(db))
            leaf = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                            "-nodes", "-days", "1", "-subj", "/CN=Disposable fixture",
                            "-keyout", str(folder / "key"), "-out", str(leaf)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            requests = []
            handle = AssistantAPI.handle
            def observe(api, method, path, *args, **kwargs):
                if api is server.assistant:
                    requests.append((method, path))
                return handle(api, method, path, *args, **kwargs)
            stack.enter_context(patch.object(AssistantAPI, "handle", observe))
            b = Browser(stack, leaf)
            b.navigate(f"http://127.0.0.1:{server.server_port}/assistant")
            b.expect("state.ready&&document.querySelectorAll('#reminders [data-reminder-id]').length===19",
                     "ordinary full list not loaded")
            b.act("$('reminderPanel').open=true;$('remText').value='unsent fixture';"
                  "$('reminderOverview').scrollIntoView({block:'start'})")
            ids = json.dumps([row["id"] for row in upcoming[:2]])
            b.expect(f"!{ids}.includes($('reminders').firstElementChild.dataset.reminderId)&&"
                     f"{ids}.every(id=>$('reminders').querySelector('[data-reminder-id=\"'+id+'\"]').getBoundingClientRect().top>innerHeight)",
                     "actual earliest tied plans must initially be below fold behind terminal history")
            b.expect("document.querySelector('#nextReminderJump:not([hidden])')?.textContent.includes('同刻 2 条')",
                     "no read-only route from earliest clock to off-screen upcoming card")
            b.act("window.beforeOrder=[...$('reminders').children].map(n=>n.dataset.reminderId);"
                  "$('nextReminderJump').click()")
            b.expect(f"document.activeElement.dataset.reminderId===window.beforeOrder.find(id=>{ids}.includes(id))&&"
                     "document.activeElement.tagName==='LI'&&"
                     "document.activeElement.getBoundingClientRect().top>=0&&"
                     "document.activeElement.getBoundingClientRect().bottom<=innerHeight&&"
                     "$('remText').value==='unsent fixture'&&"
                     "JSON.stringify(window.beforeOrder)===JSON.stringify([...$('reminders').children].map(n=>n.dataset.reminderId))",
                     "jump failed to focus and reveal only a same-instant plan, or changed existing draft/order")
            reply = Handler.reply
            def outage(handler,status,body,html=False):
                if handler.server is server and handler.command=="GET" and handler.path=="/api/assistant":
                    return reply(handler,503,{"error":"synthetic read unavailable"},html)
                return reply(handler,status,body,html)
            with patch.object(Handler,"reply",outage):
                b.act("window.refDone=false;refresh().finally(()=>window.refDone=true)")
                b.expect("window.refDone&&$('nextReminderJump').hidden&&$('reminderOverview').textContent.includes('待核对')",
                         "jump remains available for an unverified previous plan")
            b.act("window.refDone=false;refresh().finally(()=>window.refDone=true)")
            b.expect("window.refDone&&!$('nextReminderJump').hidden", "navigation did not return after verified read")
            self.assertFalse(any(method=="POST" for method,_ in requests))
            self.assertEqual(durable_next(db),before)

if __name__=="__main__":
    unittest.main()
