"""One synchronous filter redraw shares its locale formatter, not clocks or conversation data."""
from datetime import datetime, timedelta, timezone
import json
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ThreadListClockCost(dashboard.DashboardPollWebKit):
    def test_each_render_preserves_exact_local_clocks_with_one_formatter(self):
        store = self.srv.assistant.store
        # Each row has a different clock, spanning standard and daylight time.
        for i in range(256):
            stamp = (datetime(2025, 10, 1, 5, 30, tzinfo=timezone.utc)
                     + timedelta(hours=17*i)).isoformat(timespec="microseconds").replace("+00:00", "Z")
            with patch("assistant_store.utc", return_value=stamp):
                store.new_thread(f"共同项目 {i:03d}")
        self.b.act("window.loaded=false;window.testPoll().then(()=>window.loaded=true)")
        self.b.expect("window.loaded && document.querySelectorAll('#threads button').length===256","load real catalogue")
        original, browser_reads = Handler.reply, []
        def record(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent",""):
                browser_reads.append(handler.command)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",record):
            self.b.act("""(()=>{
                const original=Date.prototype.toLocaleString, Factory=Intl.DateTimeFormat,
                  opt={year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'},
                  gold=new Map(state.threads.map(t=>[t.id,original.call(new Date(t.created_at),'zh-CN',opt)])),
                  field=document.querySelector('#threadFilter'),draft=document.querySelector('#prompt'),
                  times=[],counts=[];draft.value='不要丢失未发草稿';draft.setSelectionRange(2,5);
                let setups=0,correct=true;
                try{
                  Date.prototype.toLocaleString=function(...args){setups++;return original.apply(this,args)};
                  Intl.DateTimeFormat=new Proxy(Factory,{construct(t,a,n){setups++;return Reflect.construct(t,a,n)}});
                  field.focus();
                  for (const term of ['共','共同','共同项','共同项目']){
                    setups=0;field.value=term;const start=performance.now();field.dispatchEvent(new Event('input'));
                    times.push(performance.now()-start);counts.push(setups);
                    const rows=[...document.querySelectorAll('#threads button')];
                    correct=correct&&rows.length===256&&rows.every(b=>b.nextElementSibling.textContent===gold.get(b.dataset.threadId));
                  }
                }finally{Date.prototype.toLocaleString=original;Intl.DateTimeFormat=Factory}
                window.report={times,counts,correct:correct&&document.activeElement===field&&
                  draft.value==='不要丢失未发草稿'&&draft.selectionStart===2&&draft.selectionEnd===5};
                document.title='timing:'+JSON.stringify(window.report);
            })()""")
            # Snapshot in-page measurements; no latency threshold tied to the test machine.
            import time
            end=time.monotonic()+8
            while time.monotonic()<end:
                self.b.spin(.05)
                title=self.b._title(self.b.view) or b""
                if title.startswith(b"timing:"):
                    break
            else:
                self.fail("actual filter benchmark did not finish")
            result=json.loads(title[7:])
            print("WebKit 256 conversation clocks:",result,flush=True)
            self.assertTrue(result["correct"])
            self.assertEqual(browser_reads,[])
            self.assertEqual(len(result["counts"]),4)
            self.assertTrue(all(count <= 1 for count in result["counts"]),result["counts"])
        self.assertEqual(self.turns,[])


if __name__=="__main__":
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([
        ThreadListClockCost("test_each_render_preserves_exact_local_clocks_with_one_formatter")
    ])).wasSuccessful())
