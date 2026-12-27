"""Actual reviewed enrolled presenter + mTLS (both legs and private SQLite).
Only sealed Linux WebKitGTK/X11 with disposable fixture certificates. A
metadata-only check is not a usable mobile history or chat delivery result.
"""
from contextlib import ExitStack
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_ulong, c_void_p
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

if __name__ == "__main__":
    unittest.main()
