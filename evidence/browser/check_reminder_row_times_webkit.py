"""Private WebKit: distinguish same-name reminders at a repeated local hour."""
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import os
import subprocess
import sys
import unittest

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import AssistantStore
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_native_next_reminder import durable_next
from test_task_alerts import running_httpd


class ReminderRowTimes(unittest.TestCase):
    def test_individual_rows_disambiguate_dst_and_subsecond_plans(self):
        loopback_only_linux()
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            db=folder/'plans.sqlite'
            with closing(AssistantStore(db)) as store:
                rows=[store.schedule('同名合成提醒',stamp) for stamp in (
                    '2099-11-01T05:30:00.000000+00:00',
                    '2099-11-01T06:30:00.000000+00:00',
                    '2099-11-01T06:30:00.023456+00:00')]
            before=durable_next(db)
            server=stack.enter_context(running_httpd(db))
            posts=[]
            handle=AssistantAPI.handle
            def watched(api,method,path,payload=None):
                if api is server.assistant and method=='POST': posts.append(path)
                return handle(api,method,path,payload)
            stack.enter_context(patch.object(AssistantAPI,'handle',watched))
            leaf=folder/'leaf.pem'
            subprocess.run(['openssl','req','-new','-x509','-newkey','rsa:2048','-nodes','-days','1',
                            '-subj','/CN=Disposable test','-keyout',str(folder/'key'),'-out',str(leaf)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            b=Browser(stack,leaf)
            b.navigate(f'http://127.0.0.1:{server.server_port}/assistant')
            b.expect("state.ready&&state.reminders.length===3","complete reminder list not loaded")
            ids=json.dumps([r['id'] for r in rows])
            b.act(f"""$('reminderPanel').open=true; document.documentElement.style.fontSize='145%';
                window.rowCards=()=>{ids}.map(id=>$('reminders').querySelector('[data-reminder-id="'+id+'"]'));
                const p=$('remText');p.value='保留这份草稿';p.focus()""")
            b.expect("Intl.DateTimeFormat().resolvedOptions().timeZone==='America/New_York'&&"
                     "rowCards().every(card=>card?.querySelector('button')?.textContent==='撤回提醒')",
                     "fixture or ordinary controls unavailable")
            b.expect("new Set(rowCards().map(card=>card.innerText)).size===3",
                     "actual reminder lists three indistinguishable same-name, same-minute cards")
            for index,(offset,fraction) in enumerate([('-04:00',''),('-05:00',''),('-05:00','.023456')]):
                b.expect(f"rowCards()[{index}].innerText.includes('2099-11-01 01:30:00{fraction}')&&"
                         f"rowCards()[{index}].innerText.includes('UTC{offset}')",
                         "card does not identify its own exact local plan and offset")
            b.expect("rowCards().every(card=>card.scrollWidth<=card.clientWidth+1)&&"
                     "document.activeElement===$('remText')&&$('remText').value==='保留这份草稿'",
                     "narrow large-font card clipped or focus/draft moved")
            # A malformed service clock must not be normalized into a valid-looking
            # plan. Use the normal read/render route; never click a write control.
            reply=Handler.reply
            def malformed(handler,status,body,html=False):
                if handler.server is server and handler.command=='GET' and handler.path==BASE:
                    body={**body,'reminders':[{**r,'due_at':'2099-11-31T06:30:00.000000+00:00'}
                                              if r['id']==rows[2]['id'] else r for r in body['reminders']]}
                return reply(handler,status,body,html)
            with patch.object(Handler,'reply',malformed):
                b.act("window.readFinished=false;refresh().finally(()=>window.readFinished=true)")
                b.expect("window.readFinished&&rowCards()[2].innerText.includes('原计划时间待核对')&&"
                         "!rowCards()[2].innerText.includes('UTC')","impossible date rendered as a verified time")
            self.assertEqual(posts,[])
            self.assertEqual(durable_next(db),before)


if __name__=='__main__':
    private_display()
    if os.environ.get('TZ')!='America/New_York':
        raise SystemExit(subprocess.run([sys.executable,'-sB','-m',__spec__.name],
                         env={**os.environ,'TZ':'America/New_York'},check=False).returncode)
    unittest.main()
