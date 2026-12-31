"""A known-unsent send preserves the edit without forcing pointer focus."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_uint, c_void_p
import json
import unittest
from threading import Event
from unittest.mock import patch

from evidence.mobile import test_matching_originals_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.mobile.test_enrolled_native_browser_webkit import Input
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_first_party_host import open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from test_mobile_local_provider_composed import _synthetic_provider


class UnsentEditingRange(unittest.TestCase):
    setUp = fixture.PhoneUX.setUp

    def test_interrupted_preflight_restores_selected_edit_in_place(self):
        self.exercise(((320,568,"shortcut"),(390,844,"shortcut")))

    def test_visible_send_button_preserves_interrupted_edit(self):
        self.exercise(((320,568,"pointer"),(390,844,"keyboard-button")))

    def test_reading_help_while_preflight_waits_does_not_reset_the_edit(self):
        self.exercise(((320,568,"read-help"),(390,844,"read-help")))

    def exercise(self, cases):
        with ExitStack() as stack:
            port, calls = stack.enter_context(_synthetic_provider(lambda _: 200))
            host = stack.enter_context(open_first_party_mobile_host(
                enabled=True, assistant=self.app, workbench=self.work, thread_id=self.shared,
                cert_file=self.cert, key_file=self.key, verify_private_directory=lambda _: True,
                local_model=LoopbackMobileTextProvider("synthetic", port, enabled=True, timeout_seconds=12)))
            orig, wire, drop = host._server._emit, [], Event()
            release = Event()
            release.set()
            def observe(conn, route, reply, body):
                wire.append((route, json.loads(body) if route == BOOTSTRAP_ROUTE else None))
                if route == BOOTSTRAP_ROUTE and drop.is_set():
                    if not release.wait(5):
                        return
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 8\r\n\r\n{")
                    return
                return orig(conn, route, reply, body)
            stack.enter_context(patch.object(host._server, "_emit", observe))
            stack.callback(release.set)
            b = fixture.TouchWindow(stack, self.cert)
            pointer = Input(stack,b)
            bind(CDLL("libgtk-3.so.0"),"gtk_window_move",None,c_void_p,c_int,c_int)(b.window,25,25)
            b.size(320, 568)
            b.navigate(host.origin + "/mobile/pair/")
            b.expect("document.querySelector('#invite:not(:disabled)')", "actual pair entry")
            invite = host.pairing.new_invitation(confirmed=True)
            b.act("document.querySelector('#invite').value=" + json.dumps(invite.secret) +
                  ";document.querySelector('#claim-action').click()")
            b.expect("!document.querySelector('#compare-step').hidden", "comparison")
            comp = host.pairing.snapshot().comparison
            self.assertTrue(host.pairing.approve(comp, comp.code))
            b.activate("#redeem-action")
            b.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "pair alone cannot send")
            phone, = host.pairing.snapshot().phones
            self.assertTrue(host.allow_status_for_thread(phone, confirmed=True))
            self.assertEqual(host.owner_controls.allow(phone, self.shared, confirmed=True).state, "allowed")
            b.activate("#connection-action")
            b.expect("document.querySelector('[data-el=draft]:not(:disabled)')", "actual composer")
            b.act("window.q=k=>document.querySelector('[data-el='+k+']')")
            wk = CDLL("libwebkit2gtk-4.1.so.0")
            settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
            bind(wk,"webkit_settings_set_default_font_size",None,c_void_p,c_uint)(settings,32)
            b.expect("getComputedStyle(q('draft')).fontSize==='32px'", "genuine 200% font preference")
            # WebKit can scroll a selected textarea into view after the initial
            # setSelectionRange/scrollTop but before the native action is
            # delivered. Observe the exact reading coordinates at the trusted
            # action itself, before the composer handles it. Do not move focus,
            # select or scroll here.
            b.act("""window.activation=null;
                const snapshot = (e) => {
                    const d=q('draft');
                    activation=[e.isTrusted,e.type,d===oldEditor,d.value===msg,
                        d.selectionStart,d.selectionEnd,d.selectionDirection,Math.round(d.scrollTop)];
                };
                document.addEventListener('keydown',e=>{
                    if(e.target===q('draft')&&e.ctrlKey&&e.key==='Enter')snapshot(e);
                },true);
                document.addEventListener('submit',e=>{
                    if(e.target===q('form')&&e.submitter===q('send'))snapshot(e);
                },true);""")
            for width,height,method in cases:
                b.size(width,height)
                b.act(r"""(()=>{window.msg=Array.from({length:28},(_,i)=>'第'+i+'行｜下次再确认🪷').join('\n');
                    const d=q('draft');d.focus();d.value=msg;d.dispatchEvent(new Event('input',{bubbles:true}));
                    window.activation=null;
                    window.start=msg.indexOf('12行');window.end=start+3;
                    d.setSelectionRange(start,end,'backward');d.scrollTop=d.scrollHeight/3;
                    window.scrollBefore=d.scrollTop;window.oldEditor=d;
                    Object.defineProperty(navigator,'onLine',{configurable:true,value:false});
                    dispatchEvent(new Event('offline'));
                    Object.defineProperty(navigator,'onLine',{configurable:true,value:true});
                    dispatchEvent(new Event('online'));})()""")
                b.expect("q('draft')===oldEditor&&document.activeElement===oldEditor&&q('draft').selectionEnd===end&&scrollBefore>0",
                         f"{width}px: nonterminal connectivity change did not alter the draft")
                before=len(wire)
                drop.set()
                if method == "read-help":
                    release.clear()
                if method == "pointer":
                    pointer.phone("[data-el=send]")
                elif method == "keyboard-button":
                    tab = pointer.keysym(pointer.d, 0xff09)
                    self.assertTrue(pointer.key(pointer.d,tab,1,0) and pointer.key(pointer.d,tab,0,0))
                    pointer.sync(pointer.d,0)
                    b.expect("document.activeElement===q('send')","Tab to the actual Send button")
                    # WebKit may scroll the textarea to reveal its selection
                    # on blur. Compare with the real position at activation,
                    # rather than a position from before the user's Tab.
                    b.expect("oldEditor.selectionStart===start&&oldEditor.selectionEnd===end&&"
                             "oldEditor.selectionDirection==='backward'&&oldEditor.scrollTop>0",
                             "nonempty backward selection still present before sending")
                    b.act("window.scrollBefore=oldEditor.scrollTop")
                    b.enter()
                else:
                    b.enter(ctrl=True)
                if method == "read-help":
                    try:
                        b.expect("q('state').textContent==='正在提交' && q('draft').disabled", "preflight still pending")
                        # A real keyboard activation on a different, local disclosure.
                        b.activate(".mc-help-panel summary")
                        b.expect("document.querySelector('.mc-help-panel').open && document.activeElement.matches('.mc-help-panel summary')",
                                 "reader has moved to the help disclosure")
                    finally:
                        release.set()
                b.expect("q('state').textContent==='草稿未发送'&&q('draft')!==oldEditor&&"
                         "q('draft').value===msg&&oldEditor.value===''", "known unsent; original control scrubbed")
                if method == "read-help":
                    b.expect("document.activeElement.matches('.mc-help-panel summary')", "receipt does not steal focus")
                    b.activate(".mc-help-panel summary")
                elif method != "pointer":
                    b.expect("document.activeElement===q('draft')","keyboard action returns to editable body")
                else:
                    b.expect("document.activeElement!==q('draft')","pointer failure does not open the keyboard")

                b.act("window.readingSettled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>readingSettled=true))")
                b.expect("readingSettled", "native selection and reading position settled")
                captured=pointer.read("activation", "actual send action")
                original=pointer.read("[start,end,'backward']", "original exact edit range")
                self.assertEqual(captured[:7], [True, "submit" if method in ("pointer","keyboard-button") else "keydown",
                                                True, True, *original])
                self.assertGreater(captured[7],0)
                actual=pointer.read("[q('draft').selectionStart,q('draft').selectionEnd,q('draft').selectionDirection,Math.round(q('draft').scrollTop)]",
                                    "range and reading position after interrupted preflight")
                # Exact comparison against the native action, not an earlier
                # programmatic scroll assignment that WebKit may have moved.
                expected=captured[4:]
                self.assertEqual(actual,expected,f"{width}px: known-unsent draft lost selected text or editing position")
                self.assertEqual(wire[before:],[(BOOTSTRAP_ROUTE,{})])
                self.assertEqual(list(self.app.history(self.shared)),[])
                self.assertEqual(calls(),())
            # Only volatile selection offsets were restored. No retry, text POST, read or model call.

if __name__ == "__main__":
    unittest.main()
