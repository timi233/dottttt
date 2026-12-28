"""Actual reviewed enrolled presenter + mTLS (both legs and private SQLite).
Only sealed Linux WebKitGTK/X11 with disposable fixture certificates. A
metadata-only check is not a usable mobile history or chat delivery result.
"""
from contextlib import ExitStack
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_double, c_int, c_ulong, c_void_p
import json
import os
from pathlib import Path
import subprocess
from threading import Lock
import unittest
from unittest.mock import patch

from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from evidence.mobile.test_attachment_result_keyboard_webkit import KeyboardPhone
from evidence.mobile.run_webkit_relay_draft import bind
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_ROUTE
import test_mobile_enrolled_conversation_scope as scope_fixture
import test_mobile_enrolled_pairing_listener as pair_fixture
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE


# Test-only exact synthetic resolver mapping in its own mount namespace.
def map_host(name):
    loopback_only_linux()
    if os.environ.get("DOT_TEST_PARENT_MNTNS") in (None, os.readlink("/proc/self/ns/mnt")):
        raise RuntimeError("requires separate test mount namespace")
    hosts = Path("/tmp/enrolled-presenter-hosts")
    hosts.write_text("127.0.0.1 localhost " + name + "\n", encoding="ascii")
    subprocess.run(["mount","--bind",str(hosts),"/etc/hosts"], check=True, timeout=3)


class EnrolledPhone(KeyboardPhone):
    """Use the *exact generated* public cert/hostname and enrolled client key.
    No global trust installation, ignore-all-errors or browser proxy.
    """
    def __init__(self, stack, cert, hostname, client_cert, client_key):
        super().__init__(stack, cert)
        ptr = c_void_p
        wk, gio, obj = CDLL("libwebkit2gtk-4.1.so.0"), CDLL("libgio-2.0.so.0"), CDLL("libgobject-2.0.so.0")
        unref = bind(obj,"g_object_unref",None,ptr)
        ctx = bind(wk,"webkit_web_view_get_context",ptr,ptr)(self.view)
        public = bind(gio,"g_tls_certificate_new_from_file",ptr,c_char_p,ptr)(os.fsencode(cert),None)
        private = bind(gio,"g_tls_certificate_new_from_files",ptr,c_char_p,c_char_p,ptr)(
            os.fsencode(client_cert),os.fsencode(client_key),None)
        assert public and private
        stack.callback(unref, public); stack.callback(unref, private)
        bind(wk,"webkit_web_context_allow_tls_certificate_for_host",None,ptr,ptr,c_char_p)(ctx,public,hostname.encode())
        get_scheme = bind(wk,"webkit_authentication_request_get_scheme",c_int,ptr)
        get_host = bind(wk,"webkit_authentication_request_get_host",c_char_p,ptr)
        make = bind(wk,"webkit_credential_new_for_certificate",ptr,ptr,c_int)
        authenticate = bind(wk,"webkit_authentication_request_authenticate",None,ptr,ptr)
        cancel = bind(wk,"webkit_authentication_request_cancel",None,ptr)
        free = bind(wk,"webkit_credential_free",None,ptr)
        # WEBKIT_AUTHENTICATION_SCHEME_CLIENT_CERTIFICATE_REQUESTED=7.
        # This is the generated credential for this one isolated origin only.
        self.auths = 0
        @CFUNCTYPE(c_int,ptr,ptr,ptr)
        def provide(_view, req, _):
            if get_scheme(req) != 7 or get_host(req) != hostname.encode():
                cancel(req)
                return 1
            credential=make(private,0)  # WEBKIT_CREDENTIAL_PERSISTENCE_NONE
            if not credential:
                cancel(req);return 1
            self.auths += 1
            authenticate(req,credential);free(credential)
            return 1
        self._client_auth = provide
        tag=bind(obj,"g_signal_connect_data",c_ulong,ptr,c_char_p,ptr,ptr,ptr,c_int)(
            self.view,b"authenticate",provide,None,None,0)
        stack.callback(bind(obj,"g_signal_handler_disconnect",None,ptr,c_ulong),self.view,tag)


class ReadinessPresenter(unittest.TestCase):
    setUpClass = classmethod(pair_fixture.RealEnrolledPairing.setUpClass.__func__)
    digest, server, approve = pair_fixture.RealEnrolledPairing.digest, pair_fixture.RealEnrolledPairing.server, pair_fixture.RealEnrolledPairing.approve
    client_for, open_listener = pair_fixture.RealEnrolledPairing.client_for, pair_fixture.RealEnrolledPairing.open_listener
    open_scope, select, durable_scope = (scope_fixture.EnrolledConversationKernel.open_scope,
        scope_fixture.EnrolledConversationKernel.select, scope_fixture.EnrolledConversationKernel.durable_scope)

    def start(self):
        self.listener_handle = self.open_listener(presenter_confirmed=True,readiness_confirmed=True)
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def setUp(self):
        scope_fixture.EnrolledConversationKernel.setUp(self)
        map_host(self.host)

    def test_late_pairing_receipts_respect_exit_focus(self):
        # Hold the delivery of a genuine mTLS response to application JS, not
        # the pairing protocol. Both the browser and private SQLite finish the
        # original request exactly once. No scope/status/READ capability is used.
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock: seen.append(request["raw_target"])
            return original(**request)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568); b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","enrolled entry")
            b.act("""window.holdPair='/api/mobile/pair/claim';window.releasePair=null;
                const originalFetch=window.fetch.bind(window);window.fetch=async(...args)=>{
                  const response=await originalFetch(...args);
                  if (new URL(args[0],location.href).pathname===window.holdPair && response.ok) {
                    await new Promise(resolve=>{window.releasePair=resolve;});
                    window.releasePair=null;
                  }
                  return response;
                };""")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            def wait_move_release():
                b.expect("typeof window.releasePair==='function'","actual successful receipt held")
                b.tab()
                b.expect("document.activeElement.id==='exit'","trusted Tab reached exit during wait")
                b.act("window.releasePair()")

            b.activate("#start"); wait_move_release()
            b.expect("!document.querySelector('#compare').hidden","claim still opens comparison")
            b.act("window.afterClaimFocus=document.activeElement.id")
            shown=self.pairer.pending_comparison()
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.act("window.holdPair='/api/mobile/pair/confirm'")
            b.activate("#redeem"); wait_move_release()
            b.expect("!document.querySelector('#paired').hidden","real paired receipt")
            b.act("window.afterConfirmFocus=document.activeElement.id")
            self.assertIsNotNone(self.owner.phone())
            self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            self.assertEqual(self.assistant.history(self.other["id"]),[])
            with lock: self.assertEqual(seen,[CLAIM_ROUTE,REDEEM_ROUTE,"/api/mobile/pair/confirm"])
            b.expect("afterClaimFocus==='exit'&&afterConfirmFocus==='exit'","late receipt stole Exit focus")
            b.enter()
            b.expect("document.querySelector('#exit').disabled","Enter still operates the chosen exit")

    def _clocked_scope(self, skew):
        # Only this disposable web view's JS wall clock is skewed at document
        # start. TLS, the desktop wire Date, and monotonic timers stay real.
        original = self.pairer._reply
        seen = []
        def observe(**request):
            seen.append(request["raw_target"])
            return original(**request)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer, "_reply", new=observe))
            b = EnrolledPhone(stack, self.assets/"primary.pem", self.host,
                              self.assets/"desktop.pem", self.assets/"desktop.key")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            mgr = bind(wk,"webkit_web_view_get_user_content_manager",c_void_p,c_void_p)(b.view)
            new = bind(wk,"webkit_user_script_new",c_void_p,c_char_p,c_int,c_int,c_void_p,c_void_p)
            script = new(("const originNow=Date.now.bind(Date);Date.now=()=>originNow()+("+str(skew)+")").encode(),
                         1,0,None,None)
            self.assertTrue(script)
            bind(wk,"webkit_user_content_manager_add_script",None,c_void_p,c_void_p)(mgr,script)
            bind(wk,"webkit_user_script_unref",None,c_void_p)(script)
            b.size(320,568); b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","enrolled page")
            self.assertGreater(b.auths,0)
            b.expect("Math.abs(Date.now()-(new Date()).getTime()-("+str(skew)+"))<100","handset clock offset applied")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start"); b.expect("!document.querySelector('#compare').hidden","real TLS claim")
            shown=self.pairer.pending_comparison()
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem"); b.expect("!document.querySelector('#paired').hidden","desktop approved pairing")
            self.wall[0] = int(__import__('time').time())
            grant = self.select(duration=5)
            expected = "document.querySelector('#scope-status').textContent.includes("
            b.activate("#check-scope")
            b.expect(expected+"'本次检查确认')","desktop verified share despite handset offset")
            b.expect(expected+"'已过期')","desktop expiry cannot be extended by slow handset")
            self.assertTrue(self.owner.revoke(grant,confirmed=True))
            b.activate("#check-scope")
            b.expect(expected+"'没能确认')","desktop revoked sharing stays denied")
            self.assertEqual(seen,[CLAIM_ROUTE,REDEEM_ROUTE,"/api/mobile/pair/confirm",
                                   ENROLLED_BOOTSTRAP_ROUTE,ENROLLED_BOOTSTRAP_ROUTE])
            self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            self.assertEqual(self.assistant.history(self.other["id"]),[])

    def test_desktop_share_with_fast_handset(self):
        self._clocked_scope(180000)

    def test_desktop_share_with_slow_handset(self):
        self._clocked_scope(-30000)

    def test_explicit_paired_scope_check_with_real_TLS(self):
        original = self.pairer._reply
        seen, lock = [], Lock()
        def observe(**request):
            with lock: seen.append(request["raw_target"])
            return original(**request)
        def checks():
            with lock: return seen.count(ENROLLED_BOOTSTRAP_ROUTE)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568)
            b.navigate(self.listener_handle.pairing_page())
            e="document.querySelector"
            b.expect(e+"('#start:not(:disabled)')?.getClientRects().length","actual enrolled page")
            self.assertEqual(checks(),0); self.assertGreater(b.auths,0)
            ticket = self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start")
            b.expect("!"+e+"('#compare').hidden","actual comparison from TLS")
            shown = self.pairer.pending_comparison()
            b.expect(e+"('#code').textContent==="+json.dumps(shown.code),"exact comparison")
            self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem")
            b.expect("!"+e+"('#paired').hidden&&!"+e+"('#scope-check').hidden","exact committed pairing")
            self.assertEqual(checks(),0)
            for w,h in ((320,568),(375,667),(390,844)):
                b.size(w,h);b.reachable("#check-scope")
            b.activate("#check-scope")
            b.expect(e+"('#scope-status').textContent.includes('没能确认')","paired alone is not status share")
            self.assertEqual(checks(),1)

            grant = self.select(duration=40)
            b.spin(.2);self.assertEqual(checks(),1)
            b.activate("#check-scope")
            b.expect(e+"('#scope-status').textContent.includes('本次检查确认')","explicit real scope_ready receipt")
            b.expect("!document.body.textContent.includes("+json.dumps(grant.thread)+")&&"+
                     "!document.body.textContent.includes('Existing original text')&&"+
                     "!document.body.textContent.includes('Desktop named private conversation')",
                     "must not show ID, history or title")
            self.assertEqual(checks(),2)
            gtk=CDLL("libgtk-3.so.0")
            bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
            b.expect("document.hidden&&"+e+"('#scope-status').textContent===''", "background clears status")
            bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
            bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
            b.expect("!document.hidden&&"+e+"('#scope-status').textContent.includes('再来检查')","no persisted ready")
            b.spin(.3);self.assertEqual(checks(),2)
            self.assertTrue(self.owner.revoke(grant,confirmed=True))
            b.activate("#check-scope")
            b.expect(e+"('#scope-status').textContent.includes('没能确认')", "revoked scope denied")
            self.assertEqual(checks(),3)
            # Fresh short lifetime expires locally; no automatic probe or SEND.
            self.wall[0] = int(__import__('time').time())
            self.select(duration=4)
            b.activate("#check-scope")
            b.expect(e+"('#scope-status').textContent.includes('本次检查确认')","short-lived ready")
            b.expect(e+"('#scope-status').textContent.includes('已过期')","local timer expires display")
            self.assertEqual(checks(),4)
            self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            self.assertEqual(self.assistant.history(self.other["id"]),[])
            with lock:
                self.assertEqual(set(seen),{CLAIM_ROUTE,REDEEM_ROUTE,"/api/mobile/pair/confirm",ENROLLED_BOOTSTRAP_ROUTE})

class TextPresenter(unittest.TestCase):
    setUpClass=classmethod(pair_fixture.RealEnrolledPairing.setUpClass.__func__)
    digest,server,approve=ReadinessPresenter.digest,ReadinessPresenter.server,ReadinessPresenter.approve
    client_for,open_listener=ReadinessPresenter.client_for,ReadinessPresenter.open_listener
    open_scope,select,durable_scope=ReadinessPresenter.open_scope,ReadinessPresenter.select,ReadinessPresenter.durable_scope
    def start(self):
        for refused in (dict(text_presenter_confirmed=True),
                        dict(presenter_confirmed=True,text_presenter_confirmed=True),
                        dict(presenter_confirmed=True,readiness_confirmed=True,history_confirmed=True,
                             text_presenter_confirmed=True)):
            self.assertIsNone(self.open_listener(**refused))
        self.listener_handle=self.open_listener(presenter_confirmed=True,readiness_confirmed=True,
                                                text_presenter_confirmed=True)
        self.assertIsNotNone(self.listener_handle)
        self.addCleanup(self.listener_handle.close)

    def setUp(self):
        ReadinessPresenter.setUp(self)
        from test_mobile_enrolled_text import _Synthetic
        from mobile_loopback_text_provider import LoopbackMobileTextProvider
        from mobile_enrolled_text import open_enrolled_text_channel
        self.synthetic=_Synthetic()
        self.addCleanup(self.synthetic.close)
        provider=LoopbackMobileTextProvider("fixture-only",self.synthetic.server_port,enabled=True,timeout_seconds=4)
        self.channel=open_enrolled_text_channel(enabled=True,confirmed=True,owner=self.owner,local_model=provider)
        self.assertIsNotNone(self.channel)
        self.addCleanup(self.channel.close)
        self.assistant.append(self.other["id"],"user","不同会话绝不进入本次文字")
        self.assistant.save_memory("模型不能读取的合成长期记忆")

    def exercise(self, revoked=False, late_revoke=False, expires=False):
        from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE
        from test_mobile_enrolled_text import _ANSWER
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock: seen.append((request["raw_target"],json.loads(request["body"])))
            return original(**request)
        def calls():
            with lock: return list(seen)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","actual text opt-in entry")
            b.expect("document.querySelector('#enrolled-text').hidden","no unpaired editor")
            self.assertEqual(calls(),[])
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","actual comparison")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-text').hidden","real enrolled pair")
            self.assertEqual([r for r,_ in calls()],[CLAIM_ROUTE,REDEEM_ROUTE,"/api/mobile/pair/confirm"])
            b.expect("document.querySelector('#text-composer').hidden&&document.querySelector('#text-permit').hidden",
                     "pairing alone gives no scoped text action")
            self.wall[0]=int(__import__('time').time())
            scope=self.select(duration=8 if expires else 90)
            before=calls();b.spin(.25);self.assertEqual(calls(),before)
            b.activate("#check-scope")
            b.expect("!document.querySelector('#text-permit').hidden&&!document.querySelector('#text-permit').disabled",
                     "manual scope check opens only manual permit check")
            b.activate("#text-permit")
            b.expect("document.querySelector('#text-status').textContent.includes('没能确认')&&"
                     "document.querySelector('#text-composer').hidden","scope is not text permission")
            self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[])
            self.assertIsNone(self.channel.allow_send(scope))
            permit=self.channel.allow_send(scope,confirmed=True);self.assertIsNotNone(permit)
            b.spin(.25);b.expect("document.querySelector('#text-composer').hidden","native grant alone no editor")
            b.activate("#text-permit")
            b.expect("!document.querySelector('#text-composer').hidden","explicit native permit checked")
            b.act("window.entry=document.querySelector('#text-draft');entry.value='汉'.repeat(800);entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("document.querySelector('#text-send').disabled&&entry.value.length===800","over-byte input cannot send previous draft")
            prompt="仅本轮真实登记手机发送：🌿"
            b.act("entry.value="+json.dumps(prompt)+";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","valid exact text")
            if expires:
                b.expect("document.querySelector('#text-status').textContent.includes('已到期')&&"
                         "document.querySelector('#text-send').disabled&&!entry.value",
                         "conservative local expiry clears draft")
                before=calls();b.activate("#text-send");b.spin(.25)
                self.assertEqual([r for r,_ in calls()[len(before):] if r==SEND_ROUTE],[])
                self.assertEqual(self.synthetic.requests,[])
                self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
                return
            if revoked:self.assertTrue(self.channel.revoke_send(permit,confirmed=True))
            else:self.synthetic.finish.set()
            before=calls()
            b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').hidden&&!document.querySelector('#text-read').disabled",
                     "single send leaves manual read action")
            self.assertEqual([r for r,_ in calls()[len(before):]],[SEND_ROUTE])
            self.assertEqual(calls()[-1][1]["text"],prompt)
            op=calls()[-1][1]["operation_id"]
            if revoked:
                self.assertEqual(self.synthetic.requests,[])
                self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            else:
                self.assertTrue(self.synthetic.begin.wait(3))
                self.channel._worker.join(3)
                self.assertFalse(self.channel._worker.is_alive())
                self.assertEqual(len(self.synthetic.requests),1)
                request=self.synthetic.requests[0][1]
                from mobile_loopback_text_provider import _SYSTEM
                self.assertEqual(request["messages"],[{"role":"system","content":_SYSTEM},{"role":"user","content":prompt}])
                self.assertNotIn("tools",request)
            b.expect("document.querySelector('#text-answer').hidden&&"
                     "!document.querySelector('#text-reply').textContent","no implicit read")
            if late_revoke:
                b.act("""window.oldFetch=window.fetch;window.painted=false;
                    window.watch=new MutationObserver(()=>{if(document.querySelector('#text-reply').textContent)painted=true});
                    watch.observe(document.querySelector('#text-reply'),{subtree:true,childList:true,characterData:true});
                    window.fetch=async(...args)=>{const r=await oldFetch(...args);
                      if(String(args[0]).endsWith('/chat/reply')&&r.ok&&args[1].body!=='{}'){
                        await new Promise(resolve=>window.releaseReply=resolve);
                      }return r;};""")
            before=calls();b.activate("#text-read")
            if late_revoke:
                b.expect("typeof releaseReply==='function'","real authorized reply held at browser")
                self.assertTrue(self.channel.revoke_send(permit,confirmed=True))
                b.act("releaseReply();window.fetch=oldFetch")
                b.expect("document.querySelector('#text-status').textContent.includes('暂时无法查看')&&"
                         "document.querySelector('#text-answer').hidden&&!painted&&!document.querySelector('#text-reply').textContent",
                         "native revoke before final explicit-read check prevents any body paint")
            elif revoked:
                b.expect("document.querySelector('#text-status').textContent.includes('暂时无法查看')&&"
                         "document.querySelector('#text-answer').hidden","revoked send cannot return a reply")
                self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            else:
                b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(_ANSWER),
                         "explicit exact enrolled reply")
                history=self.assistant.history(self.selected["id"])
                self.assertEqual([row["text"] for row in history],[self.original["text"],prompt,_ANSWER])
            expected_reads=[(REPLY_ROUTE,{"operation_id":op})]
            if not revoked: expected_reads.append((REPLY_ROUTE,{}))
            self.assertEqual(calls()[len(before):],expected_reads)
            self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[SEND_ROUTE])
            self.assertEqual([row["text"] for row in self.assistant.history(self.other["id"])],["不同会话绝不进入本次文字"])
            b.expect("!document.body.textContent.includes("+json.dumps(permit.selector)+")&&"
                     "!document.body.textContent.includes("+json.dumps(op)+")","no identifiers rendered")
            b.activate("#exit")
            b.expect("!document.querySelector('#text-reply').textContent&&"
                     "document.querySelector('#enrolled-text').hidden","exit clears plaintext")

    def test_explicit_one_text_and_exact_reply(self):
        self.exercise()

    def test_native_revoke_before_send_has_no_durable_message(self):
        self.exercise(revoked=True)

    def test_native_revoke_between_reply_body_and_final_check_never_paints(self):
        self.exercise(late_revoke=True)

    def expired_editor_recovery(self, *, sent_unknown=False):
        from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE
        from test_mobile_enrolled_text import _ANSWER
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append((request["raw_target"],json.loads(request["body"])))
            return original(**request)
        def calls():
            with lock:return list(seen)
        old_text="未提交的合成旧草稿，不能复活。"
        fresh_text="重新独立允许后，仅发这条新合成文字。"
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","reviewed real text page")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","real pairing")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-text').hidden","paired page")
            self.wall[0]=int(__import__('time').time())
            first=self.select(duration=8)
            permit=self.channel.allow_send(first,confirmed=True);self.assertIsNotNone(permit)
            b.activate("#check-scope");b.expect("!document.querySelector('#text-permit').disabled","scope confirmed")
            b.activate("#text-permit");b.expect("!document.querySelector('#text-composer').hidden","first editor")
            b.act("window.entry=document.querySelector('#text-draft');entry.value="+json.dumps(old_text)+
                  ";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","old editor contains actual unsent text")
            if sent_unknown:
                # Independently deliver exactly one real SEND, but withhold
                # its receipt from JS. The phone has never seen a terminal
                # answer, even if the desktop has already persisted one.
                b.act("""window.savedFetch=window.fetch;
                    window.fetch=async(...a)=>{const r=await savedFetch(...a);
                      if(String(a[0]).endsWith('/chat/send'))throw Error('synthetic lost receipt');
                      return r;
                    };""")
                self.synthetic.finish.set();b.activate("#text-send")
                b.expect("document.querySelector('#text-status').textContent.includes('尚未确认')&&"
                         "!document.querySelector('#text-read').hidden&&document.querySelector('#text-next').hidden",
                         "uncertain send remains exact read-only")
                self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
                self.assertFalse(self.channel._worker.is_alive())
                b.act("window.fetch=savedFetch")
            b.expect("document.querySelector('#text-status').textContent.includes('已到期')&&"
                     "document.querySelector('#text-send').disabled&&!entry.value&&document.querySelector('#text-answer').hidden",
                     "expired before any send scrubs old body")
            self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[SEND_ROUTE] if sent_unknown else [])
            self.assertEqual(len(self.synthetic.requests),int(sent_unknown))
            expected_history=[self.original["text"],old_text,_ANSWER] if sent_unknown else [self.original["text"]]
            self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],expected_history)
            self.assertTrue(self.channel.revoke_send(permit,confirmed=True))
            self.assertTrue(self.owner.revoke(first,confirmed=True))
            self.wall[0]=int(__import__('time').time())
            second=self.select(duration=90)
            second_permit=self.channel.allow_send(second,confirmed=True);self.assertIsNotNone(second_permit)
            self.assertNotEqual(second_permit.selector,permit.selector)
            self.assertEqual(second.thread,first.thread)
            b.expect("document.querySelector('#text-composer').hidden","independent native permission not auto-pulled")
            before=calls()
            b.activate("#check-scope")
            if sent_unknown:
                b.expect("document.querySelector('#scope-status').textContent.includes('已确认电脑选定')&&"
                         "document.querySelector('#text-permit').hidden&&document.querySelector('#text-next').hidden&&"
                         "document.querySelector('#text-composer').hidden&&!entry.value",
                         "even new native authority cannot rearm a page with a sent, unverified expired operation")
                self.assertEqual([r for r,_ in calls()[len(before):]],[ENROLLED_BOOTSTRAP_ROUTE])
                self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[SEND_ROUTE])
                self.assertEqual(len(self.synthetic.requests),1)
                self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],expected_history)
                return
            b.expect("!document.querySelector('#text-permit').hidden&&!document.querySelector('#text-permit').disabled",
                     "known-unsent expiry cannot strand this already paired page after a new native authorization")
            # Separate controlled stale-selector fault: deliver a genuine new
            # same-origin TLS response, changing only its selector to the
            # previous expired editor's value at the browser boundary.
            # The final server remains untouched; the phone must not reopen.
            b.act("""window.oldFetch=window.fetch;window.staleInjected=0;
                window.fetch=async(...a)=>{const r=await oldFetch(...a);
                  if(String(a[0]).endsWith('/chat/reply')&&r.ok&&a[1].body==='{}'){
                    const body=await r.clone().json();
                    if(body.state==='send_ready'){
                      body.grant="""+json.dumps(permit.selector)+""";
                      const bytes=new TextEncoder().encode(JSON.stringify(body));
                      if(bytes.byteLength!==Number(r.headers.get('Content-Length'))||r.type!=='basic')throw Error('fixture mismatch');
                      staleInjected++;
                      return {status:r.status,type:r.type,url:r.url,headers:r.headers,
                        arrayBuffer:()=>Promise.resolve(bytes.buffer)};
                    }
                  }return r;
                };""")
            b.activate("#text-permit")
            b.expect("staleInjected===1&&document.querySelector('#text-composer').hidden&&!entry.value&&"
                     "!document.querySelector('#text-permit').disabled",
                     "prior expired selector never opens a new editor")
            b.act("window.fetch=oldFetch")
            b.activate("#text-permit")
            b.expect("!document.querySelector('#text-composer').hidden&&!entry.value&&!entry.isConnected&&"
                     "!document.querySelector('#text-draft').value&&document.querySelector('#text-send').disabled",
                     "fresh, different selector may display blank new editor")
            self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[])
            b.act("window.entry=document.querySelector('#text-draft');entry.value="+json.dumps(fresh_text)+
                  ";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","new typed text ready")
            self.synthetic.finish.set()
            b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').disabled&&!document.querySelector('#text-read').hidden","new send only")
            self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
            self.assertFalse(self.channel._worker.is_alive())
            b.activate("#text-read")
            b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(_ANSWER),"new precise reply")
            sends=[packet for route,packet in calls() if route==SEND_ROUTE]
            self.assertEqual(len(sends),1)
            self.assertEqual(sends[0]["text"],fresh_text);self.assertEqual(sends[0]["grant"],second_permit.selector)
            self.assertEqual(len(self.synthetic.requests),1)
            self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],
                             [self.original["text"],fresh_text,_ANSWER])
            self.assertEqual([row["text"] for row in self.assistant.history(self.other["id"])],
                             ["不同会话绝不进入本次文字"])

    def test_expired_unsent_editor_requires_fresh_selector_then_only_new_text_sends(self):
        self.expired_editor_recovery()

    def test_expired_sent_unknown_editor_stays_read_only_even_after_new_native_grant(self):
        self.expired_editor_recovery(sent_unknown=True)

    def return_after_background(self, *, verified):
        """Two separately native-approved same-thread turns, not a real iPhone.
        A genuine prior answer may be cleared by backgrounding, while its own
        verified terminal receipt must not be confused with an unread send.
        """
        from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE
        from test_mobile_enrolled_text import _ANSWER
        from mobile_loopback_text_provider import _SYSTEM
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append((request["raw_target"],json.loads(request["body"])))
            return original(**request)
        def calls():
            with lock:return list(seen)
        first_text="第一条合成：已经发送的问句。"
        second_text="第二条合成：返回页面后明确发送的新问句。"
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","text page")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","real paired compare")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-text').hidden","paired page")
            self.wall[0]=int(__import__('time').time())
            first=self.select(duration=90)
            permit=self.channel.allow_send(first,confirmed=True);self.assertIsNotNone(permit)
            b.activate("#check-scope");b.expect("!document.querySelector('#text-permit').disabled","scope confirmed")
            b.activate("#text-permit");b.expect("!document.querySelector('#text-composer').hidden","first editor")
            b.act("window.entry=document.querySelector('#text-draft');entry.value="+json.dumps(first_text)+
                  ";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","first exact input")
            self.synthetic.finish.set();b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').disabled&&!document.querySelector('#text-read').hidden",
                     "first submitted with explicit read")
            self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
            self.assertFalse(self.channel._worker.is_alive())
            first_packets=[packet for route,packet in calls() if route==SEND_ROUTE]
            self.assertEqual(len(first_packets),1)
            op=first_packets[0]["operation_id"]
            if verified:
                before=calls();b.activate("#text-read")
                b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(_ANSWER)+
                         "&&!document.querySelector('#text-next').hidden","first complete answer visibly verified")
                self.assertEqual(calls()[len(before):],[(REPLY_ROUTE,{"operation_id":op}),(REPLY_ROUTE,{})])
            else:
                b.expect("document.querySelector('#text-next').hidden&&document.querySelector('#text-answer').hidden",
                         "completed on PC is not a verified phone reply")
            history=[self.original["text"],first_text,_ANSWER]
            self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],history)
            # Authentic GTK window visibility lifecycle; do not substitute a
            # synthetic visibilitychange event or a forged verified receipt.
            gtk=CDLL("libgtk-3.so.0")
            before=calls()
            bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
            b.expect("document.hidden&&document.querySelector('#text-answer').hidden&&"+
                     "!document.querySelector('#text-reply').textContent&&!entry.value",
                     "background scrubs all private presentation")
            self.assertTrue(self.channel.revoke_send(permit,confirmed=True))
            self.assertTrue(self.owner.revoke(first,confirmed=True))
            self.wall[0]=int(__import__('time').time())
            second=self.select(duration=90)
            second_permit=self.channel.allow_send(second,confirmed=True);self.assertIsNotNone(second_permit)
            self.assertEqual(first.thread,second.thread)
            self.assertNotEqual(permit.selector,second_permit.selector)
            # Native regrant while phone is hidden must not implicitly fetch.
            bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
            bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
            b.expect("!document.hidden&&document.querySelector('#text-composer').hidden&&"+
                     "document.querySelector('#text-answer').hidden&&!document.querySelector('#text-reply').textContent&&"+
                     "!entry.value","foreground retains no private old content or editor")
            b.spin(.25);self.assertEqual(calls(),before)
            self.assertEqual(len(self.synthetic.requests),1)
            # Even important old read attempts with a new native grant cannot
            # return the old reply, and must not confuse the two permissions.
            b.activate("#text-read")
            b.expect("document.querySelector('#text-answer').hidden&&"+
                     "!document.querySelector('#text-read').disabled&&"+
                     "document.querySelector('#text-status').textContent.includes("+
                     ("'上一条回复此前已收到'" if verified else "'暂时无法查看'")+")",
                     "native revoked old result remains unreadable")
            self.assertEqual(calls()[len(before):],[(REPLY_ROUTE,{"operation_id":op})])
            if not verified:
                b.expect("document.querySelector('#text-next').hidden&&document.querySelector('#text-permit').hidden",
                         "unknown/unread exact old operation cannot be retired to another send")
                before=calls()
                b.activate("#check-scope")
                b.expect("document.querySelector('#scope-status').textContent.includes('已确认电脑选定')&&"+
                         "document.querySelector('#text-composer').hidden&&document.querySelector('#text-next').hidden&&"+
                         "document.querySelector('#text-permit').hidden",
                         "fresh share cannot unlock unknown old turn")
                self.assertEqual([route for route,_ in calls()[len(before):]],[ENROLLED_BOOTSTRAP_ROUTE])
                self.assertEqual([r for r,_ in calls() if r==SEND_ROUTE],[SEND_ROUTE])
                self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],history)
                return
            b.expect("!document.querySelector('#text-next').hidden&&!document.querySelector('#text-next').disabled",
                     "known verified terminal turn, despite privacy scrub, must permit explicit next")
            before=calls()
            b.activate("#text-next")
            b.expect("document.activeElement.id==='check-scope'&&document.querySelector('#text-composer').hidden&&"+
                     "document.querySelector('#text-permit').hidden","next retires only local old turn")
            b.spin(.25);self.assertEqual(calls(),before)
            b.activate("#check-scope")
            b.expect("!document.querySelector('#text-permit').hidden&&!document.querySelector('#text-permit').disabled",
                     "independent scope check after explicit next")
            b.activate("#text-permit")
            b.expect("!document.querySelector('#text-composer').hidden&&!entry.value&&!entry.isConnected&&"+
                     "!document.querySelector('#text-draft').value&&document.querySelector('#text-send').disabled",
                     "blank, separately permitted new editor")
            self.assertEqual([route for route,_ in calls()[len(before):]],[ENROLLED_BOOTSTRAP_ROUTE,REPLY_ROUTE])
            self.assertEqual(len(self.synthetic.requests),1)
            b.act("window.entry=document.querySelector('#text-draft');entry.value="+json.dumps(second_text)+
                  ";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            b.expect("!document.querySelector('#text-send').disabled","second message newly entered")
            self.synthetic.begin.clear()
            b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').disabled&&!document.querySelector('#text-read').hidden",
                     "second send leaves explicit read")
            self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
            self.assertFalse(self.channel._worker.is_alive())
            b.activate("#text-read")
            b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(_ANSWER),"second exact reply")
            packets=[packet for route,packet in calls() if route==SEND_ROUTE]
            self.assertEqual(len(packets),2);self.assertEqual(packets[1]["grant"],second_permit.selector)
            self.assertNotEqual(packets[1]["operation_id"],op)
            self.assertEqual([packet["text"] for packet in packets],[first_text,second_text])
            self.assertEqual(len(self.synthetic.requests),2)
            self.assertEqual(self.synthetic.requests[1][1]["messages"],
                             [{"role":"system","content":_SYSTEM},{"role":"user","content":second_text}])
            self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],
                             history+[second_text,_ANSWER])
            self.assertEqual([row["text"] for row in self.assistant.history(self.other["id"])],
                             ["不同会话绝不进入本次文字"])

    def test_background_cleared_verified_reply_can_prepare_independent_next(self):
        self.return_after_background(verified=True)

    def test_background_unread_reply_keeps_previous_operation_read_only(self):
        self.return_after_background(verified=False)

    def test_unsent_background_editor_retires_ime_lifetime_under_fresh_permission(self):
        # Actual enrolled loopback mTLS and GTK visibility. Synthetic IME
        # callback events deliberately target the previous native DOM node;
        # this tests node lifetime, not acceptance of an actual phone IME.
        from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE
        from test_mobile_enrolled_text import _ANSWER
        old_text="旧合成草稿，不得在新许可中恢复"
        fresh_text="新许可下独立输入的合成消息"
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append((request["raw_target"],json.loads(request["body"])))
            return original(**request)
        def calls():
            with lock:return list(seen)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","reviewed actual enrolled page")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","actual comparison")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-text').hidden","paired")
            self.wall[0]=int(__import__('time').time())
            first=self.select(duration=90)
            permit=self.channel.allow_send(first,confirmed=True);self.assertIsNotNone(permit)
            b.activate("#check-scope");b.expect("!document.querySelector('#text-permit').disabled","first share")
            b.activate("#text-permit");b.expect("!document.querySelector('#text-composer').hidden","first editor")
            b.act("window.oldEditor=document.querySelector('#text-draft');oldEditor.value="+json.dumps(old_text)+
                  ";oldEditor.dispatchEvent(new Event('input',{bubbles:true}));"
                  "oldEditor.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));"
                  "oldEditor.value+='候选';oldEditor.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true}))")
            b.expect("oldEditor.value.includes('候选')&&document.querySelector('#text-send').disabled",
                     "old uncommitted IME candidate never sent")
            before=calls()
            gtk=CDLL("libgtk-3.so.0")
            bind(gtk,"gtk_widget_hide",None,c_void_p)(b.window)
            b.expect("document.hidden&&!oldEditor.value&&document.querySelector('#text-composer').hidden",
                     "actual background scrubs local old editor")
            self.assertTrue(self.channel.revoke_send(permit,confirmed=True))
            self.assertTrue(self.owner.revoke(first,confirmed=True))
            self.wall[0]=int(__import__('time').time())
            second=self.select(duration=90)
            fresh=self.channel.allow_send(second,confirmed=True);self.assertIsNotNone(fresh)
            self.assertEqual(first.thread,second.thread);self.assertNotEqual(fresh.selector,permit.selector)
            bind(gtk,"gtk_widget_show_all",None,c_void_p)(b.window)
            bind(gtk,"gtk_window_present",None,c_void_p)(b.window)
            b.expect("!document.hidden&&document.querySelector('#text-composer').hidden&&!oldEditor.value",
                     "foreground does not restore private draft or permit")
            b.act("window.clearReason=document.querySelector('#text-status').textContent")
            b.spin(.2);self.assertEqual(calls(),before)
            self.assertEqual(self.assistant.history(self.selected["id"]),[self.original])
            self.assertEqual(self.synthetic.requests,[])
            b.activate("#check-scope")
            b.expect("!document.querySelector('#text-permit').disabled","fresh explicit scope")
            b.activate("#text-permit")
            b.expect("!document.querySelector('#text-composer').hidden&&!document.querySelector('#text-draft').value&&"
                     "document.querySelector('#text-send').disabled","fresh explicit permit with blank editor")
            self.assertEqual([r for r,_ in calls()[len(before):]],[ENROLLED_BOOTSTRAP_ROUTE,REPLY_ROUTE])
            b.act("window.newEditor=document.querySelector('#text-draft');"
                  "newEditor.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));"
                  "newEditor.value="+json.dumps(fresh_text)+";newEditor.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true}))")
            b.expect("newEditor.value==="+json.dumps(fresh_text)+"&&document.querySelector('#text-send').disabled",
                     "new IME composition is live and not sendable")
            b.act("oldEditor.value="+json.dumps(old_text+"迟到候选")+";"
                  "oldEditor.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'迟到候选'}));"
                  "oldEditor.dispatchEvent(new InputEvent('input',{bubbles:true}))")
            try:
                b.expect("newEditor.value==="+json.dumps(fresh_text)+"&&document.querySelector('#text-send').disabled",
                         "old IME callback cannot overwrite or release currently composing new editor")
            except AssertionError:
                b.expect("newEditor.value==="+json.dumps(old_text+"迟到候选")+
                         "&&!document.querySelector('#text-send').disabled",
                         "old editor callback did not leave the new composition intact")
                self.fail("retired old preedit entered the fresh authorized editor")
            b.expect("oldEditor!==newEditor&&!oldEditor.isConnected&&!oldEditor.value&&clearReason.includes('草稿未提交')&&"
                     "clearReason.includes('已清除')","old lifetime is detached and known-unsent clear is explained")
            b.act("newEditor.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'消息'}))")
            b.expect("!document.querySelector('#text-send').disabled&&newEditor.value==="+json.dumps(fresh_text),
                     "only current composition may enable exact new send")
            self.synthetic.finish.set()
            b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').disabled&&!document.querySelector('#text-read').hidden",
                     "one explicit new send")
            self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
            self.assertFalse(self.channel._worker.is_alive())
            self.assertEqual(len(self.synthetic.requests),1)
            sent=[packet for route,packet in calls() if route==SEND_ROUTE]
            self.assertEqual(len(sent),1);self.assertEqual(sent[0]["grant"],fresh.selector)
            self.assertEqual(sent[0]["text"],fresh_text)
            b.activate("#text-read")
            b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(_ANSWER),"exact fresh reply")
            self.assertEqual([row["text"] for row in self.assistant.history(self.selected["id"])],
                             [self.original["text"],fresh_text,_ANSWER])
            self.assertEqual([row["text"] for row in self.assistant.history(self.other["id"])],
                             ["不同会话绝不进入本次文字"])

    def test_long_enrolled_reply_is_keyboard_scrollable_in_large_text(self):
        """Real mTLS/WebKit layout and key events; fixed synthetic reply only."""
        from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE
        import test_mobile_enrolled_text as provider_fixture
        response="\n".join(f"{i+1:02}｜合成的长回复内容，只用于验证窄屏键盘阅读与文字放大。"
                         for i in range(42))
        prompt="合成键盘阅读请求"
        original=self.pairer._reply
        seen,lock=[],Lock()
        def observe(**request):
            with lock:seen.append((request["raw_target"],json.loads(request["body"])))
            return original(**request)
        def calls():
            with lock:return list(seen)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.pairer,"_reply",new=observe))
            stack.enter_context(patch.object(provider_fixture,"_ANSWER",response))
            b=EnrolledPhone(stack,self.assets/"primary.pem",self.host,
                            self.assets/"desktop.pem",self.assets/"desktop.key")
            b.size(320,568);b.navigate(self.listener_handle.pairing_page())
            b.expect("document.querySelector('#start:not(:disabled)')?.getClientRects().length","actual enrolled entry")
            ticket=self.pairer.new_invitation(confirmed=True)
            b.act("document.querySelector('#invitation').value="+json.dumps(ticket.secret))
            b.activate("#start");b.expect("!document.querySelector('#compare').hidden","actual comparison")
            shown=self.pairer.pending_comparison();self.assertTrue(self.pairer.approve(shown,shown.code,confirmed=True))
            b.activate("#redeem");b.expect("!document.querySelector('#enrolled-text').hidden","actual pair")
            self.wall[0]=int(__import__('time').time())
            scope=self.select(duration=90)
            permit=self.channel.allow_send(scope,confirmed=True);self.assertIsNotNone(permit)
            b.activate("#check-scope");b.expect("!document.querySelector('#text-permit').disabled","share confirmed")
            b.activate("#text-permit");b.expect("!document.querySelector('#text-composer').hidden","separate permit")
            b.act("const entry=document.querySelector('#text-draft');entry.value="+json.dumps(prompt)+
                  ";entry.dispatchEvent(new Event('input',{bubbles:true}))")
            self.synthetic.finish.set()
            b.activate("#text-send")
            b.expect("!document.querySelector('#text-read').hidden&&!document.querySelector('#text-read').disabled",
                     "one explicit send leaves read")
            self.assertTrue(self.synthetic.begin.wait(3));self.channel._worker.join(3)
            self.assertFalse(self.channel._worker.is_alive())
            b.activate("#text-read")
            b.expect("document.querySelector('#text-reply').textContent==="+json.dumps(response),"verified long exact reply")
            self.assertEqual(len(self.synthetic.requests),1)
            sends=[p for r,p in calls() if r==SEND_ROUTE];self.assertEqual(len(sends),1)
            op=sends[0]["operation_id"]
            self.assertEqual([p for r,p in calls() if r==REPLY_ROUTE][-2:],[{"operation_id":op},{}])
            before=calls()
            # Use WebKit's actual per-view text-only zoom (no injected layout
            # style), retaining the same 320px handset viewport.
            wk=CDLL("libwebkit2gtk-4.1.so.0")
            settings=bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_zoom_text_only",None,c_void_p,c_int)(settings,1)
            set_zoom=bind(wk,"webkit_web_view_set_zoom_level",None,c_void_p,c_double)
            set_zoom(b.view,1.45);b.spin(.2)
            b.expect("innerWidth===320&&document.documentElement.scrollWidth<=innerWidth&&"+
                     "document.querySelector('#text-reply').scrollHeight>document.querySelector('#text-reply').clientHeight",
                     "large-text reply genuinely overflows its bounded vertical region but not viewport horizontally")
            b.act("document.querySelector('#check-scope').focus();")
            b.tab()
            try:
                b.expect("document.activeElement===document.querySelector('#text-reply')",
                         "keyboard reaches the scrollable verified reply before next action")
            except AssertionError:
                b.expect("document.activeElement===document.querySelector('#text-next')",
                         "reply not keyboard reachable")
                self.fail("keyboard skipped the long reply region to the next-send action")
            b.expect("document.querySelector('#text-reply').getAttribute('role')==='region'&&"+
                     "document.getElementById(document.querySelector('#text-reply').getAttribute('aria-labelledby')).textContent==='电脑的回复'",
                     "focused scroll region is labeled by the visible heading")
            b.act("document.querySelector('#text-reply').scrollTop=0")
            # Actual X11 PageDown, not programmatic scroll or a forged key.
            x11,xt=CDLL("libX11.so.6"),CDLL("libXtst.so.6")
            d=bind(x11,"XOpenDisplay",c_void_p,c_char_p)(None);self.assertTrue(d)
            stack.callback(bind(x11,"XCloseDisplay",c_int,c_void_p),d)
            page_down=bind(x11,"XKeysymToKeycode",c_int,c_void_p,c_ulong)(d,0xff56)
            press=bind(xt,"XTestFakeKeyEvent",c_int,c_void_p,c_int,c_int,c_ulong)
            self.assertTrue(press(d,page_down,1,0) and press(d,page_down,0,0))
            bind(x11,"XSync",c_int,c_void_p,c_int)(d,0)
            b.expect("document.activeElement===document.querySelector('#text-reply')&&document.querySelector('#text-reply').scrollTop>0",
                     "real PageDown scrolls inside the reply while focus stays there")
            b.tab()
            b.expect("document.activeElement===document.querySelector('#text-next')","next remains reachable after reading")
            self.assertEqual(calls(),before)
            b.enter()
            b.expect("document.querySelector('#text-answer').hidden&&!document.querySelector('#text-reply').textContent&&"+
                     "document.activeElement===document.querySelector('#check-scope')",
                     "explicit local next hides and scrubs the retired reply region")
            self.assertEqual(calls(),before)
            self.assertEqual([r["text"] for r in self.assistant.history(self.selected["id"])],
                             [self.original["text"],prompt,response])

    def test_expired_permit_clears_draft_without_send(self):
        self.exercise(expires=True)


if __name__ == "__main__":
    unittest.main()
