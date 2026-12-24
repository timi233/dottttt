"""Opt-in private WebKit timing contrast, never Windows Edge acceptance.

Run: bash evidence/mobile/run_webkit_relay_draft.sh preflight-deadline
Real SQLite commits with synthetic holds; no real data or external service.
"""
from contextlib import contextmanager
import json
import re, unittest
from threading import local
from time import monotonic,sleep
from unittest.mock import patch
from assistant_api import AssistantAPI
from assistant_store import AssistantStore
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter,private_display
from evidence.browser.preflight_receipt_deadline import LIMIT_MS, READ_FROZEN_WITNESS, WITNESS, read_frozen_witness
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit

BASE="/api/assistant"
SOURCE="Rejected before chat submission"
ERROR="Synthetic preflight rejected"

class PreflightDeadline(DashboardPollWebKit):
    def scenario(self,delay):
        original_handle,original_tx=AssistantAPI.handle,AssistantStore._tx
        wire=local();phases=[];posts=[]
        start=monotonic()
        def handle(api,method,path,*args,**kwargs):
            wire.first=method=="POST" and path==BASE+"/threads"
            try:
                if method=="POST":
                    phases.append((path.rsplit("/",1)[-1],monotonic()-start))
                    posts.append(path)
                if method=="POST" and re.fullmatch(BASE+r"/threads/[a-f0-9]{32}/proposals",path):
                    raise ValueError(ERROR)
                result=original_handle(api,method,path,*args,**kwargs)
                if wire.first:phases.append(("create-completed",monotonic()-start))
                return result
            finally:wire.first=False
        @contextmanager
        def delayed(store,write=False):
            with original_tx(store,write):
                yield
                if write and getattr(wire,"first",False):sleep(delay)
        b=self.b
        with patch.object(AssistantAPI,"handle",handle),patch.object(AssistantStore,"_tx",delayed):
            b.act("const p=document.querySelector('#prompt');p.value="+json.dumps(SOURCE)+";p.focus();")
            b.act("("+WITNESS+")("+json.dumps([SOURCE,ERROR])+")")
            # Try the prohibited dynamic-string path outside the automation
            # call's execution scope, under the stock served page's CSP.
            b.act("window.__cspEvalBlocked=null;setTimeout(()=>{try{eval('1+1');"
                  "window.__cspEvalBlocked=false}catch(e){window.__cspEvalBlocked=e.name==='EvalError'}},0)")
            b.expect("window.__cspEvalBlocked===true","stock page CSP did not block dynamic string evaluation")
            b.expect("document.activeElement.id==='prompt' && window.__rejectedPreflight.start===null","fixture editor not ready")
            serial=0
            def read():
                nonlocal serial
                serial+=1
                prefix=f"measure:{serial}:"
                # WebKit's direct evaluation channel executes the very same
                # read function; title is only a synthetic result transport.
                b.act("document.title="+json.dumps(prefix)+"+JSON.stringify(("+READ_FROZEN_WITNESS+")())")
                end=monotonic()+.6
                while monotonic()<end:
                    b.spin(.015)
                    title=b._title(b.view)
                    if title and title.startswith(prefix.encode()):
                        return json.loads(title.decode()[len(prefix):])
                raise AssertionError("private WebKit witness read did not complete")
            start=monotonic();ctrl_enter(b.view)
            val=read_frozen_witness(read)
            observed=(monotonic()-start)*1000
        self.assertEqual(len(posts),2)
        thread,=self.api.request(BASE)["threads"]
        self.assertEqual(posts,[BASE+"/threads",BASE+"/threads/"+thread["id"]+"/proposals"])
        self.assertEqual(self.api.request(BASE+"/threads/"+thread["id"])["messages"],[])
        print(f"delay={delay:.3f}s actual browser stable UX={val:.1f}ms polling observed={observed:.1f}ms "
              f"phases={[(x,round(t*1000,1)) for x,t in phases]} old_poll_gate={observed<=LIMIT_MS} browser_gate={val<=LIMIT_MS}",flush=True)
        return val,observed
    def test_normal(self):
        a,b=self.scenario(1.5);self.assertLessEqual(a,LIMIT_MS);self.assertLess(b,LIMIT_MS)
    def test_boundary(self):
        self.scenario(4.90)
    def test_forced_slow(self):
        a,b=self.scenario(5.05);self.assertGreater(a,LIMIT_MS);self.assertGreater(b,LIMIT_MS)

if __name__=="__main__":
    private_display()
    suite=unittest.TestSuite(PreflightDeadline(n) for n in ("test_normal","test_boundary","test_boundary","test_boundary","test_forced_slow"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
