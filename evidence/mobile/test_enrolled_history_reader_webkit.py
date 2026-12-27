"""Actual pinned direct enrolled desktop-origin reader: private WebKitGTK,
isolated mTLS, and synthetic SQLite. No relay, model, browser proxy or phone.
"""
from contextlib import ExitStack
from ctypes import CDLL,c_void_p
import json
from threading import Lock
from time import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_api import AssistantAPI, OFFLINE, ROOT
from evidence.mobile import test_enrolled_readiness_presenter_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_enrolled_pairing import CONFIRM_ROUTE

BOOT="/api/mobile/enrolled/history/bootstrap"
READ="/api/mobile/enrolled/history/read"
ITEM="document.querySelector('#history-messages')"
STATUS="document.querySelector('#history-status')"
TEXT="周末碰面。 <strong>不是标签</strong> 🌿\n请看原文。"


class EnrolledHistory(unittest.TestCase):
    setUpClass=classmethod(fixture.pair_fixture.RealEnrolledPairing.setUpClass.__func__)
    digest,server,approve=fixture.ReadinessPresenter.digest,fixture.ReadinessPresenter.server,fixture.ReadinessPresenter.approve
    client_for,open_listener=fixture.ReadinessPresenter.client_for,fixture.ReadinessPresenter.open_listener
    open_scope,select,durable_scope=fixture.ReadinessPresenter.open_scope,fixture.ReadinessPresenter.select,fixture.ReadinessPresenter.durable_scope
    setUp=fixture.ReadinessPresenter.setUp

    def start(self):
        self.listener_handle=self.open_listener(presenter_confirmed=True,history_confirmed=True)
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def test_direct_paired_reader_freeze_and_revoke(self):
        before=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append(request["raw_target"])
            return before(**request)
        def count(route):
            with lock:return seen.count(route)
        def save(thread,text):
            result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+thread+"/turns",
                {"id":str(uuid4()),"text":text})
            self.assertEqual(result["turn"]["state"],"complete")
        save(self.selected["id"],TEXT);save(self.other["id"],"Never reveal this different conversation.")
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","actual paired origin page")
            self.assertEqual((count(BOOT),count(READ)),(0,0))
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.expect("!document.querySelector('#compare').hidden","actual comparison")
            shown=self.pairer.pending_comparison()
            b.expect("document.querySelector('#code').textContent==="+json.dumps(shown.code),"exact comparison")
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem")
            b.expect("!document.querySelector('#paired').hidden&&!document.querySelector('#enrolled-history').hidden",
                     "exact committed pairing and separately enabled reader")
            self.assertEqual((count(BOOT),count(READ)),(0,0))
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable("#history-action")
            # Script-generated click is not the next actual owner gesture.
            b.act("document.querySelector('#history-action').click()")
            b.spin(.25);self.assertEqual((count(BOOT),count(READ)),(0,0))
            b.activate("#history-action")
            b.expect(STATUS+".textContent.includes('未能确认')&&"+ITEM+".hidden","pair alone grants no history")
            self.assertEqual((count(BOOT),count(READ)),(1,0))

            self.wall[0]=int(time())
            scope=self.select(duration=90)
            def allow():
                shown=self.owner.history_review(scope)
                self.assertIsNotNone(shown)
                grant=self.owner.grant_history(shown,confirmed=True)
                self.assertIsNotNone(grant)
                return grant
            b.activate("#history-action")
            b.expect(STATUS+".textContent.includes('未能确认')&&"+ITEM+".hidden","scope status alone grants no history")
            self.assertEqual((count(BOOT),count(READ)),(2,0))
            history=allow()
            b.spin(.15);self.assertEqual(count(READ),0)
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".querySelector('li p')?.textContent==="+json.dumps(TEXT)+"&&"+
                     ITEM+".querySelectorAll('li p')[1]?.textContent==="+json.dumps(OFFLINE),
                     "physical read text and generated fixed receipt after explicit tap")
            b.expect(ITEM+".children.length===2&&!"+ITEM+".querySelector('p strong')&&"+
                     "!document.body.textContent.includes('Existing original text')&&"+
                     "!document.body.textContent.includes('Never reveal this')&&"+
                     "!document.body.textContent.includes("+json.dumps(scope.thread)+")","literal text and scope privacy")
            self.assertEqual(count(READ),1)
            b.act("window.sameTextNode="+ITEM+".firstChild")
            save(self.selected["id"],"Late desktop addition should not reappear in frozen snapshot.")
            expected=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
            b.spin(2.05)
            b.expect(ITEM+".firstChild===sameTextNode&&!"+ITEM+".textContent.includes('Late desktop')",
                     "metadata polling never rereads/replaces the frozen body")
            self.assertEqual(count(READ),1)

            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","explicit native revoke scrubs already visible history")
            history=allow()
            # A real successful READ wire arrives, but JS promise delivery is
            # delayed. Withdraw and regrant same exact thread before resolving
            # its genuine response object; no fake body or proof is created.
            b.act("""window.oldFetch=window.fetch;window.oldReady=false;window.latePaint=false;
                window.fetch=async (...args)=>{const r=await oldFetch(...args);
                  if(String(args[0]).endsWith('/history/read')&&r.status===200){
                    await new Promise(resolve=>{window.releaseOld=resolve;window.oldReady=true;});
                  } return r;};
                window.observer=new MutationObserver(()=>{if(document.querySelector('#history-messages').textContent)latePaint=true;});
                observer.observe(document.querySelector('#history-messages'),{childList:true,subtree:true,characterData:true});""")
            b.activate("#history-action")
            b.expect("window.oldReady===true", "old real read receipt arrived")
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            history=allow()
            b.act("releaseOld();window.fetch=oldFetch")
            b.expect(STATUS+".textContent.includes('已变更')&&"+ITEM+".hidden&&!latePaint",
                     "old approved 200 never paints after same-thread regrant")
            self.assertEqual(count(READ),2)
            b.act("observer.disconnect();delete window.releaseOld;delete window.sameTextNode")
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".textContent.includes('Late desktop')","new explicit read shows new reviewed snapshot")
            self.assertEqual(count(READ),3)
            gtk=CDLL('libgtk-3.so.0')
            bind(gtk,'gtk_widget_hide',None,c_void_p)(b.window)
            b.expect("document.hidden&&"+ITEM+".hidden&&!"+ITEM+".textContent","actual background clears disclosure")
            bind(gtk,'gtk_widget_show_all',None,c_void_p)(b.window)
            bind(gtk,'gtk_window_present',None,c_void_p)(b.window)
            b.expect("!document.hidden&&"+ITEM+".hidden&&!document.querySelector('#enrolled-history').hidden",
                     "foreground must not auto-read")
            b.spin(2.0);self.assertEqual(count(READ),3)
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))

            self.wall[0]=int(time())
            shown=self.owner.history_review(scope)
            self.assertIsNotNone(shown)
            history=self.owner.grant_history(shown,confirmed=True,duration=5)
            self.assertIsNotNone(history)
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden","short grant actually read")
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","terminal expiry removes text")
            self.assertEqual(count(READ),4)
            with lock:
                self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],expected)

if __name__=="__main__":
    unittest.main()
