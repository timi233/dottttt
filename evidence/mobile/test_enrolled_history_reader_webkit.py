"""Actual pinned direct enrolled desktop-origin reader: private WebKitGTK,
isolated mTLS, and synthetic SQLite. No relay, model, browser proxy or phone.
"""
from contextlib import ExitStack
from ctypes import CDLL,c_char_p,c_double,c_int,c_ulong,c_void_p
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
from mobile_enrolled_phone_request import PhoneRequestAction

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

    def test_stalled_liveness_is_unknown_and_recovers_only_on_explicit_read(self):
        # A real authorized metadata recheck arrives at the phone, but its
        # JS delivery stalls beyond the local display lease. The desktop
        # grant is still live; inability to recheck must not be called a
        # desktop revocation/expiry, nor allow stale data to remain visible.
        before=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock: seen.append(request["raw_target"])
            return before(**request)
        def count(route):
            with lock: return seen.count(route)
        result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
            {"id":str(uuid4()),"text":TEXT})
        self.assertEqual(result["turn"]["state"],"complete")
        self.assistant.append(self.other["id"],"user","另一个会话保持隔离。")
        expected=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","actual reader page")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","actual TLS claim")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-history').hidden","committed pairing")
            self.wall[0]=int(time());scope=self.select(duration=90)
            review=self.owner.history_review(scope);self.assertIsNotNone(review)
            history=self.owner.grant_history(review,confirmed=True);self.assertIsNotNone(history)
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".querySelector('li p').textContent==="+json.dumps(TEXT),
                     "real reviewed history")
            self.assertEqual(count(READ),1)
            b.act("""window.originalFetch=window.fetch;
                window.fetch=async(...args)=>{const response=await originalFetch(...args);
                  if(String(args[0]).endsWith('/history/bootstrap')&&response.ok){
                    await new Promise(resolve=>window.releaseProbe=resolve);
                  } return response;};""")
            b.expect("typeof releaseProbe==='function'","actual successful liveness response held")
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","display lease fails closed")
            self.assertTrue(self.owner.history_current(history),"desktop grant itself has not changed or expired")
            b.expect(STATUS+".textContent.includes('未能确认')&&!"+STATUS+".textContent.includes('已变更')",
                     "unknown receipt was falsely labelled a changed or expired desktop authorization")
            b.expect("document.querySelector('#history-action').textContent==='重新查看'","explicit retry entry")
            probes=count(BOOT)
            b.act("""window.lateDisclosure=false;
                window.watchProbe=new MutationObserver(()=>{if(document.querySelector('#history-messages').textContent)
                  lateDisclosure=true;});
                watchProbe.observe(document.querySelector('#history-messages'),{subtree:true,childList:true,characterData:true});
                releaseProbe();window.fetch=originalFetch""")
            b.spin(.4)
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent&&!lateDisclosure",
                     "late real response never restores even transient disclosure")
            b.act("watchProbe.disconnect()")
            self.assertEqual((count(BOOT),count(READ)),(probes,1))
            self.assertTrue(self.owner.history_current(history))
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".querySelector('li p').textContent==="+json.dumps(TEXT),
                     "manual retry under same still-valid reviewed grant")
            self.assertEqual(count(READ),2)
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","revocation still clears")
            b.activate("#history-action")
            b.expect(STATUS+".textContent.includes('未能确认')&&"+ITEM+".hidden",
                     "manual retry cannot read after actual owner revoke")
            self.assertEqual(count(READ),2)
            with lock: self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],expected)

    def test_long_read_arrives_in_visible_viewport_without_stealing_navigation(self):
        # Real reviewed mTLS body, during which a person can remain at the
        # explicit read button or navigate elsewhere. A readable first line
        # must arrive on screen without a second navigation gesture.
        before=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock: seen.append(request["raw_target"])
            return before(**request)
        for i in range(3):
            result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
                {"id":str(uuid4()),"text":str(i)+" "+"这是较长的同一会话文字，仅用于实际阅读。 "*22})
            self.assertEqual(result["turn"]["state"],"complete")
        self.assistant.append(self.other["id"],"user","不同会话仅作隔离对照。")
        expected=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_zoom_text_only",None,c_void_p,c_int)(settings,1)
            bind(wk,"webkit_web_view_set_zoom_level",None,c_void_p,c_double)(b.view,2.0)
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","reader entry")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","real TLS comparison")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-history').hidden","paired reader")
            self.wall[0]=int(time());scope=self.select(duration=90)
            def allow():
                review=self.owner.history_review(scope);self.assertIsNotNone(review)
                grant=self.owner.grant_history(review,confirmed=True);self.assertIsNotNone(grant)
                return grant
            history=allow()
            b.reachable("#history-action") # the actual centered phone viewport
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".children.length===6","actual approved body")
            b.expect("""(()=>{
                const list=document.querySelector('#history-messages'),p=list.querySelector('li p');
                const range=document.createRange();range.setStart(p.firstChild,0);range.setEnd(p.firstChild,2);
                const r=range.getBoundingClientRect(),box=list.getBoundingClientRect();
                return r.top>=Math.max(0,box.top)&&r.bottom<=Math.min(innerHeight,box.bottom)
                    &&r.left>=0&&r.right<=innerWidth;
            })()""","first approved message readable immediately after explicit gesture")
            b.expect("document.activeElement.id==='history-action'||document.activeElement.id==='history-messages'",
                     "reading keeps related keyboard focus")
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent&&document.activeElement.id==='history-action'",
                     "revocation clears exact body and returns reading focus")
            history=allow()
            b.act("""window.originalFetch=window.fetch;
                window.fetch=async (...args)=>{const response=await originalFetch(...args);
                  if(String(args[0]).endsWith('/history/read')&&response.ok){
                    await new Promise(resolve=>window.releaseRead=resolve);
                  } return response;};""")
            b.reachable("#history-action");b.activate("#history-action")
            b.expect("typeof releaseRead==='function'","real reviewed reply in flight")
            b.tab();b.expect("document.activeElement.id==='exit'","user moved away during read")
            b.act("releaseRead();window.fetch=originalFetch;")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".children.length===6","approved body arrived while navigating")
            b.expect("document.activeElement.id==='exit'","late results leave unrelated focus alone")
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent&&document.activeElement.id==='exit'",
                     "revocation retains unrelated focus")
            with lock:
                self.assertEqual(seen.count(READ),2)
                self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],expected)

    def test_small_reader_with_large_browser_text(self):
        # This is real browser text zoom, not manually adjusted DOM CSS. A
        # low-vision user must still see the exact six-digit comparison on a
        # 320-pixel phone before the separately reviewed conversation opens.
        before=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock: seen.append(request["raw_target"])
            return before(**request)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_zoom_text_only",None,c_void_p,c_int)(settings,1)
            zoom = bind(wk,"webkit_web_view_set_zoom_level",None,c_void_p,c_double)
            zoom(b.view,2.0)
            b.size(320,568)
            b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","large-text entry")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.expect("!document.querySelector('#compare').hidden","actual mTLS comparison")
            shown=self.pairer.pending_comparison()
            b.expect("document.querySelector('#code').textContent==="+json.dumps(shown.code)+
                     "&&document.querySelector('#code').getAttribute('aria-label')==="+
                     json.dumps("配对码："+' '.join(shown.code)), "exact six digits")
            b.act("document.querySelector('#code').scrollIntoView({block:'center'})")
            b.expect("""(()=>{
              const code=document.querySelector('#code'),rect=code.getBoundingClientRect(),
                    range=document.createRange();range.selectNodeContents(code);
              const lines=[...range.getClientRects()];
              return lines.length>0 && lines.every(line=>line.left>=rect.left-1&&line.right<=rect.right+1&&
                    line.left>=0&&line.right<=innerWidth&&line.top>=0&&line.bottom<=innerHeight) &&
                document.documentElement.scrollWidth<=innerWidth;
            })()""","all six digits visible in narrow viewport at 200 percent text")
            zoom(b.view,1.0)
            b.expect("""(()=>{
              const range=document.createRange();range.selectNodeContents(document.querySelector('#code'));
              return range.getClientRects().length===1&&document.documentElement.scrollWidth<=innerWidth;
            })()""","normal text still displays the code on one line")
            zoom(b.view,2.0)
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.reachable("#redeem")
            b.activate("#redeem")
            b.expect("!document.querySelector('#enrolled-history').hidden","paired enrolled history")
            b.reachable("#history-action")
            with lock: self.assertEqual(seen,[CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE])
            # Visible large text must not imply authorization has changed.
            b.activate("#history-action")
            b.expect(STATUS+".textContent.includes('未能确认')&&"+ITEM+".hidden","no history before review")
            self.wall[0]=int(time())
            result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
                {"id":str(uuid4()),"text":TEXT})
            self.assertEqual(result["turn"]["state"],"complete")
            scope=self.select(duration=40)
            review=self.owner.history_review(scope);self.assertIsNotNone(review)
            history=self.owner.grant_history(review,confirmed=True);self.assertIsNotNone(history)
            expected=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".querySelector('li p').textContent==="+json.dumps(TEXT),
                     "actual reviewed text at enlarged browser text")
            b.expect(ITEM+".scrollWidth<="+ITEM+".clientWidth&&document.documentElement.scrollWidth<=innerWidth",
                     "reading is vertically reachable without horizontal clipping")
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","revocation still scrubs")
            with lock:
                self.assertEqual(seen.count(READ),1)
                self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],expected)

    def test_read_entry_load_failure_preserves_single_use_invite(self):
        # Cause one real reviewed history-script GET to fail at the private
        # TLS host (no fake JS response). Preserve the unused invite and
        # reopen the actual page on the same enrolled browser.
        serve, before = self.listener_handle._serve_asset, self.pairer._reply
        dropped, posts, lock = [], [], Lock()
        fault = [True]
        def asset(conn,target,headers,deadline):
            if target == PhoneRequestAction.ENROLLED_PAIR_HISTORY.value and fault[0]:
                with lock: dropped.append(target)
                return
            return serve(conn,target,headers,deadline)
        def observe(**request):
            with lock: posts.append(request["raw_target"])
            return before(**request)
        def recorded():
            with lock: return list(posts)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.listener_handle, "_serve_asset", new=asset))
            stack.enter_context(patch.object(self.pairer, "_reply", new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568)
            ticket=self.pairer.new_invitation(confirmed=True)
            b.navigate(self.listener_handle.pairing_page())
            for _ in range(50):
                b.spin(.1)
                if dropped: break
            self.assertTrue(dropped)
            b.expect("document.readyState==='complete'","actual page settled after asset loss")
            self.assertGreater(b.auths,0)
            b.spin(.5)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.spin(.45)
            self.assertEqual(recorded(),[],"read entry unavailable but one-use invitation sent")
            b.expect("document.querySelector('#start').disabled&&"
                     "document.querySelector('#invitation').disabled&&"
                     "document.querySelector('#status').textContent.includes('刷新')",
                     "must explain failed load before enabling claim")
            self.assertIsNone(self.owner.phone())

            fault[0]=False
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            bind(wk,"webkit_web_view_reload",None,c_void_p)(b.view)
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length",
                     "same mTLS page becomes usable after refresh")
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.expect("!document.querySelector('#compare').hidden","original unused invitation works")
            shown=self.pairer.pending_comparison()
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem")
            b.expect("!document.querySelector('#enrolled-history').hidden","history entry initialized")
            self.assertEqual(recorded(),[CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE])
            # No extra permission or automatic read on successful recovery.
            b.activate("#history-action")
            b.expect(STATUS+".textContent.includes('未能确认')&&"+ITEM+".hidden","pair alone does not read")
            self.wall[0]=int(time())
            result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
                {"id":str(uuid4()),"text":TEXT})
            self.assertEqual(result["turn"]["state"],"complete")
            scope=self.select(duration=40)
            review=self.owner.history_review(scope)
            self.assertIsNotNone(review)
            history=self.owner.grant_history(review,confirmed=True)
            self.assertIsNotNone(history)
            expected=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
            b.spin(.25);self.assertEqual(recorded().count(READ),0)
            b.activate("#history-action")
            b.expect("!"+ITEM+".hidden&&"+ITEM+".querySelector('li p')?.textContent==="+json.dumps(TEXT),
                     "actual separately approved same-conversation read")
            self.assertTrue(self.owner.revoke_history(history,confirmed=True))
            b.expect(ITEM+".hidden&&!"+ITEM+".textContent","actual revoke scrubs history")
            self.assertEqual(recorded().count(READ),1)
            self.assertEqual(set(recorded()),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],expected)

    def test_long_reader_revoke_recovers_action_without_moving_other_focus(self):
        # A long reviewed snapshot on a small phone is scrolled with real
        # keyboard navigation. Revoking while the owner reads removes that
        # named region; its keyboard focus must land on the remaining action.
        before=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append(request["raw_target"])
            return before(**request)
        def count(route):
            with lock:return seen.count(route)
        for i in range(3):
            result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
                {"id":str(uuid4()),"text":str(i)+" "+("这是较长的合成对话，仅用于阅读。 " * 25)})
            self.assertEqual(result["turn"]["state"],"complete")
        self.assistant.append(self.other["id"],"user","另一个会话，永远不会显示")
        original=[self.assistant.history(t["id"]) for t in (self.selected,self.other)]
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=fixture.EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                                   self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","enrolled page")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.expect("!document.querySelector('#compare').hidden","actual comparison")
            shown=self.pairer.pending_comparison()
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem")
            b.expect("!document.querySelector('#enrolled-history').hidden","paired history entry")
            self.wall[0]=int(time())
            scope=self.select(duration=90)
            def grant():
                shown=self.owner.history_review(scope)
                self.assertIsNotNone(shown)
                result=self.owner.grant_history(shown,confirmed=True)
                self.assertIsNotNone(result)
                return result

            x11,xt=CDLL('libX11.so.6'),CDLL('libXtst.so.6')
            d=bind(x11,'XOpenDisplay',c_void_p,c_char_p)(None)
            self.assertTrue(d)
            stack.callback(bind(x11,'XCloseDisplay',c_int,c_void_p),d)
            key=bind(x11,'XKeysymToKeycode',c_int,c_void_p,c_ulong)(d,0xff56)
            press=bind(xt,'XTestFakeKeyEvent',c_int,c_void_p,c_int,c_int,c_ulong)
            sync=bind(x11,'XSync',c_int,c_void_p,c_int)
            def page_down():
                self.assertTrue(press(d,key,1,0) and press(d,key,0,0))
                sync(d,0)
            for reading in (True,False):
                history=grant()
                b.activate("#history-action")
                b.expect("!"+ITEM+".hidden&&"+ITEM+".scrollHeight>"+ITEM+".clientHeight&&"+
                         ITEM+".children.length===6","six long, reviewed rows visible")
                b.tab()
                b.expect("document.activeElement==="+ITEM,"real Tab visits the scrolling history")
                # Real XTest PageDown, not a synthetic scroll or focus event.
                page_down()
                b.expect(ITEM+".scrollTop>0","actual PageDown traverses long history")
                b.spin(.35);b.act("window.readingOffset="+ITEM+".scrollTop;window.readingNode="+ITEM+".firstChild")
                probes=count(BOOT)
                b.spin(2.05)
                b.expect(ITEM+".scrollTop===readingOffset&&"+ITEM+".firstChild===readingNode",
                         "same-grant metadata poll changed reading position or DOM")
                self.assertGreater(count(BOOT),probes)

                if not reading:
                    b.tab();b.expect("document.activeElement.id==='exit'","person moved to Exit")
                seen_reads=count(READ)
                self.assertTrue(self.owner.revoke_history(history,confirmed=True))
                b.expect(ITEM+".hidden&&!"+ITEM+".textContent","actual revoke scrubs text")
                b.expect("document.activeElement.id==="+json.dumps("history-action" if reading else "exit"),
                         "revocation lost reader focus or stole unrelated focus")
                self.assertEqual(count(READ),seen_reads,"focus restoration must not request a body")
                # A renewed grant by itself still does not open reading again.
                if reading:
                    result=AssistantAPI(self.assistant).handle("POST",ROOT+"/threads/"+self.selected["id"]+"/turns",
                        {"id":str(uuid4()),"text":"新一次已审阅的合成记录"+"访问历史时会看到这一条。" * 18})
                    self.assertEqual(result["turn"]["state"],"complete")
                    original[0]=self.assistant.history(self.selected["id"])
                    next_grant=grant()
                    b.spin(.25);self.assertEqual(count(READ),seen_reads)
                    b.enter()
                    b.expect("!"+ITEM+".hidden","explicit Enter opens renewed grant")
                    b.expect(ITEM+".scrollTop===0&&"+ITEM+".textContent.includes('新一次已审阅的合成记录')&&!"
                             +ITEM+".querySelector('p').textContent.startsWith('0 ')",
                             "newly reviewed body still opened at old scroll offset or old first item")
                    self.assertTrue(self.owner.revoke_history(next_grant,confirmed=True))
                    b.expect(ITEM+".hidden","second read scrubbed")
                    self.assertEqual(count(READ),seen_reads+1)
            self.assertEqual(count(READ),3)
            with lock:self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,CONFIRM_ROUTE,BOOT,READ})
            self.assertEqual([self.assistant.history(t["id"]) for t in (self.selected,self.other)],original)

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
