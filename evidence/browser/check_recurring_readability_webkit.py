"""Private real WebKit, ordinary recurring cards and narrow layout; no model or device."""
from ctypes import CDLL,c_void_p,c_int
from datetime import datetime,timedelta,timezone
import json
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind

ROUTE=BASE+"/recurring"


class RecurringReadability(unittest.TestCase):
    setUp=fixture.DashboardPollWebKit.setUp

    def resize(self,width,height):
        gtk=CDLL("libgtk-3.so.0")
        window=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
        bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)(window,width,height)
        self.b.expect(f"innerWidth==={width}","private viewport not reached")

    def observe_title(self,expression):
        self.b.act("document.title='rcAudit:'+JSON.stringify("+expression+")")
        end=monotonic()+3
        while monotonic()<end:
            self.b.spin(.02);title=self.b._title(self.b.view) or b""
            if title.startswith(b"rcAudit:{"):return json.loads(title[len(b"rcAudit:"):])
        self.fail("browser layout witness unavailable")

    def test_saved_distinct_zones_and_last_trigger_need_explicit_readable_context(self):
        epoch=self.api.request(ROUTE)["epoch"];first,second=uuid4().hex,uuid4().hex
        rows=[]
        for ident,text,zone,minute,weekday in (
                (first,"晨间计划——本地工作区的合成提醒 "+("A"*120),"UTC+05:45","08:30",None),
                (second,"每周复盘——已停用的合成提醒","America/Argentina/Buenos_Aires","22:45",2)):
            rows.append(self.api.request(ROUTE,{"op":"create","epoch":epoch,"id":ident,"text":text,
                       "zone":zone,"minute":minute,"weekday":weekday})["rule"])
        self.api.request(ROUTE,{"op":"stop","epoch":epoch,"id":second,"revision":rows[1]["revision"]})
        self.srv.assistant.store.tick(datetime.now(timezone.utc)+timedelta(days=1))
        stored=self.api.request(ROUTE)["rules"];active=next(r for r in stored if r["id"]==first)
        self.assertTrue(active["active"]);self.assertIsNotNone(active["last_day"])
        writes=[];original=AssistantAPI.handle
        def monitor(api,method,path,payload=None):
            if api is self.srv.assistant and method=="POST":writes.append((path,payload))
            return original(api,method,path,payload)
        with patch.object(AssistantAPI,"handle",monitor):
            self.b.act("document.querySelector('#recurringPanel').open=true")
            self.b.expect("document.querySelectorAll('#rcRules [data-rc-id]').length===2&&!document.querySelector('#rcCreate').disabled","two actual saved rules not loaded")
            texts=[];metrics=[]
            for width,height in ((1160,800),(320,780),(390,844)):
                self.resize(width,height)
                self.b.act("document.querySelector('#recurringPanel').scrollIntoView({block:'start'})")
                active_card=f"document.querySelector('[data-rc-id={json.dumps(first)}]').closest('li')"
                inactive_card=f"document.querySelector('[data-rc-id={json.dumps(second)}]').closest('li')"
                expression="""(()=>{const panel=document.querySelector('#recurringPanel'),list=document.querySelector('#rcRules'),
                form=document.querySelector('#recurringForm'),a="""+active_card+",b="+inactive_card+""";
                const dim=x=>[x.clientWidth,x.scrollWidth];
                return {width:innerWidth,form:dim(form),panel:dim(panel),list:dim(list),a:dim(a),b:dim(b),
                  timeLabel:document.querySelector('label[for=rcTime]').innerText,zoneLabel:document.querySelector('label[for=rcZone]').innerText,
                  active:a.innerText,inactive:b.innerText,buttons:[...list.querySelectorAll('button')].map(x=>Math.round(x.getBoundingClientRect().height))};})()"""
                self.b.act("document.title='rcAudit:pending'")
                witness=self.observe_title(expression);metrics.append(witness)
                texts.append((witness["active"],witness["inactive"],witness["timeLabel"],witness["zoneLabel"]))
                print("ACTUAL_RECURRING_LAYOUT",json.dumps(witness,ensure_ascii=False),flush=True)
            # First verify in the actual stock DOM/viewports before requiring
            # semantic rule-time and last-trigger context.
            self.assertEqual(writes,[],"reading rendered rules changed owner state")
            self.assertEqual(self.api.request(ROUTE)["rules"],stored)
            for view in metrics:
                self.assertTrue(all(view[key][0]+1>=view[key][1] for key in ("form","panel","list","a","b")),
                                "recurring controls or text overflowed horizontally")
                if view["width"]<=650:self.assertTrue(all(h>=44 for h in view["buttons"]))
            for active_text,inactive_text,time_label,zone_label in texts:
                self.assertIn("规则时区",time_label,"local time does not say which clock is selected")
                self.assertIn("规则",zone_label)
                self.assertIn("计划时刻",active_text)
                self.assertIn("UTC+05:45",active_text);self.assertIn("固定偏移",active_text)
                self.assertIn(active["last_day"],active_text,"durable last occurrence invisible")
                self.assertIn("最近触发日",active_text)
                self.assertIn("America/Argentina/Buenos_Aires",inactive_text)
                self.assertIn("地区时区",inactive_text)
                self.assertIn("未启用",inactive_text)
                self.assertIn("未启用时不会触发",inactive_text)


if __name__=="__main__":
    private_display();unittest.main(verbosity=2)
