"""Real ordinary reminder/follow-up forms in a private WebKitGTK timezone."""
from datetime import datetime
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from test_ordinary_reminder_local_time import NY_GAP, NY_FOLD, NORMAL, expected_utc


class ManualLocalTimeWebKit(DashboardPollWebKit):
    def test_actual_manual_forms_never_guess_local_time(self):
        zone=os.environ["TZ"]
        z=ZoneInfo(zone)
        b=self.b
        b.expect(f"Intl.DateTimeFormat().resolvedOptions().timeZone==={json.dumps(zone)} || ("
                 f"{json.dumps(zone)}==='UTC'&&Intl.DateTimeFormat().resolvedOptions().timeZone==='Etc/UTC')",
                 "actual browser timezone differs from fixture")
        if zone=="America/New_York":
            scenarios=[(area,value,False) for area in ("reminders","followups") for value in (NY_GAP,NY_FOLD)]
            scenarios += [(area,NORMAL,True) for area in ("reminders","followups")]
        elif zone=="Australia/Lord_Howe":
            scenarios=[("reminders","2099-10-04 02:15",False),("followups","2099-04-05 01:45",False),
                       ("reminders",NORMAL,True),("followups",NORMAL,True)]
        else:
            # Those wall times are entirely valid in UTC/China; do not blindly
            # reject particular calendar days or require a DST timezone.
            scenarios=[("reminders",NY_GAP,True),("followups",NY_FOLD,True)]
        posts=[]; observed=[]
        original=AssistantAPI.handle
        def capture(api,method,path,payload=None):
            if method=="POST" and path in (BASE+"/reminders",BASE+"/followups") and payload and "text" in payload:
                posts.append((path,payload.copy()))
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",capture):
            for area,when,valid in scenarios:
                panel,form,textbox,timebox=("reminderPanel","remForm","remText","remTime") if area=="reminders" else (
                    "followupPanel","followupForm","followText","followTime")
                button=f"document.querySelector('#{form} button')"
                b.act(f"document.querySelector('#{panel}').open=true")
                fields=[(textbox,"fixture explicit item"),(timebox,when.replace(" ","T"))]
                if area=="followups":fields.append(("followStep","fixture next step"))
                for key,value in fields:
                    b.act(f"{{const f=document.getElementById({json.dumps(key)});f.value={json.dumps(value)};"
                          "f.dispatchEvent(new Event('input',{bubbles:true}));}")
                # Test readiness only; do not alter the real request/handler,
                # timezone model, Date, fetch, receipt or form submit logic.
                b.act("document.querySelector('#notice').textContent=''")
                before=len(posts)
                b.act(f"{button}.click()")
                b.expect(f"!{button}.disabled && (document.querySelector('#notice').textContent.includes('未来')||"
                         "document.querySelector('#notice').textContent.includes('夏令时')||"
                         "document.querySelector('#notice').textContent.includes('不存在')||"
                         "document.querySelector('#notice').textContent.includes('重复')||"
                         "document.querySelector('#notice').textContent.includes('跟进已记录')||"
                         "document.querySelector('#notice').textContent.includes('提醒已设定'))",
                         "actual manual form outcome did not settle")
                b.spin(.12)
                due=[p[1]["due_at"] for p in posts[before:]]
                observed.append((area,when,due))
                if not due:
                    # A rejected value must stay in the actual editor; no
                    # pending create pointer or silent corrected submission.
                    step_check=("document.getElementById('followStep').value==='fixture next step'&&"
                                if area=="followups" else "")
                    b.expect(f"document.getElementById({json.dumps(timebox)}).value==={json.dumps(when.replace(' ','T'))}&&"
                             f"document.getElementById({json.dumps(textbox)}).value==='fixture explicit item'&&"
                             +step_check+"document.querySelector('#notice').textContent.includes('夏令时')",
                             "invalid local wall time not explained and preserved")
        durable=self.api.request(BASE)
        expected=[]
        for area,when,valid in scenarios:
            due=[datetime.fromisoformat(expected_utc(z,when)).isoformat(timespec="microseconds")] if valid else []
            expected.append((area,when,due))
        self.assertEqual(observed,expected,f"actual durable plan count={len(durable['reminders'])}")
        self.assertEqual(len(durable["reminders"]),sum(s[2] for s in scenarios))
        self.assertEqual(len(durable["followups"]),sum(s[2] for s in scenarios if s[0]=="followups"))
        self.assertEqual(durable["alerts"],[])


if __name__=="__main__":
    private_display()
    if len(sys.argv)==3 and sys.argv[1]=="--zone":
        if sys.argv[2] not in ("America/New_York","Australia/Lord_Howe","UTC","Asia/Shanghai"):
            raise SystemExit(2)
        if os.environ.get("TZ")!=sys.argv[2]:raise SystemExit(2)
        time.tzset()
        raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([
            ManualLocalTimeWebKit("test_actual_manual_forms_never_guess_local_time")])).wasSuccessful())
    # Separate real WebKit process lifetimes so each synthetic TZ is set
    # before its engine and worker start; no system-wide timezone change.
    for zone in ("America/New_York","Australia/Lord_Howe","UTC","Asia/Shanghai"):
        env={**os.environ,"TZ":zone}
        child=subprocess.run([sys.executable,"-sB","-m",__spec__.name,"--zone",zone],env=env,check=False)
        if child.returncode:raise SystemExit(child.returncode)
