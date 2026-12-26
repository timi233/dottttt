"""A delayed initial overview must not adopt an unassigned draft for an old thread.

Opt in under the disposable X11/WebKitGTK/loopback runner. Only synthetic chat
records; no model, user device, or persistent browser profile.
"""
from contextlib import contextmanager
from ctypes import CDLL, c_int, c_void_p
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class FirstDraftDestination(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def resize(self, width, height):
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(window, width, height)
        self.b.expect(f"innerWidth==={width}", "test viewport not reached")

    @contextmanager
    def awaiting_first_overview(self, remembered):
        store = self.srv.assistant.store
        a, b = [store.new_thread("合成同名会话")["id"] for _ in range(2)]
        for thread, message in ((a, "Earlier A"), (b, "Earlier B")):
            store.append(thread, "user", message)
        self.b.act(f"localActive('{a}')" if remembered else "localActive(null)")
        self.b.expect(f"savedActive()==='{a}'" if remembered else "savedActive()===null", "remembered thread fixture")
        entered, release = Event(), Event()
        prior = Handler.reply
        writes = []
        def hold(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "GET" and handler.path == BASE and status == 200 and not entered.is_set():
                    entered.set()
                    if not release.wait(20):
                        raise AssertionError("held initial overview did not release")
                elif handler.command == "POST":
                    writes.append((handler.path, status))
            return prior(handler, status, body, html)
        with patch.object(Handler, "reply", hold):
            self.release.set()  # real turn reply is not itself under fault
            try:
                self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                self.held(entered)
                self.b.expect("!state.ready&&active===null&&$('chatTitle').textContent==='开始新的对话'&&!$('prompt').disabled",
                              "unassigned first-use editor not visible during held overview")
                yield a, b, release, writes
            finally:
                release.set()

    def test_desktop_first_draft_sends_to_new_thread_not_stale_saved_destination(self):
        self.resize(1160, 800)
        store = self.srv.assistant.store
        with self.awaiting_first_overview(remembered=True) as (a, b, release, writes):
            self.b.act("$('prompt').focus();document.execCommand('insertText',false,'Synthetic unassigned question');"
                       "$('prompt').setSelectionRange(5,9)")
            self.b.expect("$('prompt').value==='Synthetic unassigned question'&&document.activeElement.id==='prompt'",
                          "ordinary editing failed")
            self.assertFalse(writes)
            release.set()
            self.b.expect("state.ready&&!$('send').disabled&&document.querySelectorAll('#threads button').length===2&&"
                          "($('messages').querySelector('.bubble')||$('messages').querySelector('[data-empty-history]'))",
                          "first real overview did not paint")
            self.b.expect("document.activeElement.id==='prompt'&&$('prompt').value==='Synthetic unassigned question'&&"
                          "$('prompt').selectionStart===5&&$('prompt').selectionEnd===9", "first read changed draft selection")
            ctrl_enter(self.b.view)
            self.b.expect("!sending&&$('prompt').value===''&&[...document.querySelectorAll('#messages .human p')].some("
                          "n=>n.textContent==='Synthetic unassigned question')", "keyboard turn did not get a committed receipt")
            users = lambda thread: [m["text"] for m in store.history(thread) if m["role"] == "user"]
            self.assertEqual(users(a), ["Earlier A"], "unassigned composition was actually POSTed into saved old conversation")
            self.assertEqual(users(b), ["Earlier B"])
            created = [r["id"] for r in self.api.request(BASE)["threads"] if r["id"] not in (a,b)]
            self.assertEqual(len(created), 1)
            self.assertEqual(users(created[0]), ["Synthetic unassigned question"])
            self.assertEqual([p for p,s in writes if p.endswith("/turns")], [BASE+"/threads/"+created[0]+"/turns"])
            self.assertTrue(all(s==200 for _,s in writes))

    def test_narrow_ime_preedit_without_committed_text_does_not_adopt_latest(self):
        self.resize(390, 844)
        with self.awaiting_first_overview(remembered=False) as (a,b,release,writes):
            self.b.act("$('prompt').focus();$('prompt').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));")
            self.b.expect("document.activeElement.id==='prompt'&&$('prompt').value===''", "empty preedit fixture failed")
            release.set()
            self.b.expect("state.ready&&document.querySelectorAll('#threads button').length===2", "real overview missing")
            self.b.expect("active===null&&!document.querySelector('#threads [aria-current=true]')&&"
                          "$('messages').textContent.includes('直接发送')&&document.activeElement.id==='prompt'",
                          "background startup selected latest conversation in the middle of composition")
            self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'新'}));"
                       "document.execCommand('insertText',false,'新草稿');window.testPoll().then(()=>window.rechecked=true)")
            self.b.expect("window.rechecked&&active===null&&$('prompt').value==='新草稿'&&"
                          "!document.querySelector('#messages .human')", "unassigned draft moved on next refresh")
            self.assertFalse(writes)

    def test_clean_start_still_restores_remembered_thread(self):
        with self.awaiting_first_overview(remembered=True) as (a,b,release,writes):
            release.set()
            self.b.expect(f"active==='{a}'&&document.querySelector('#messages .human p')?.textContent==='Earlier A'&&"
                          "$('prompt').value===''", "clean startup failed to restore old conversation")
            self.assertFalse(writes)


if __name__ == "__main__":
    private_display()
    main(defaultTest="FirstDraftDestination")
