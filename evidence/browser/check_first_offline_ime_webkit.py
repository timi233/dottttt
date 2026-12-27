"""Atomic first-message exact receipt while Chinese composition is unfinished.

Ordinary private WebKit with explicit DOM preedit events and real HTTP/SQLite.
It does not claim a physical input method or external model/device acceptance.
"""
import json
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_first_offline_webkit import FirstOffline, ROUTE, RAW
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class FirstOfflineIME(TestCase):
    setUp=FirstOffline.setUp
    held=FirstOffline.held
    draft=FirstOffline.draft
    start=FirstOffline.start
    wire=FirstOffline.wire
    poll=InlineEvidenceRefresh.poll
    choose=InlineEvidenceRefresh.choose

    def preedit(self):
        self.b.act("$('prompt').focus();$('prompt').setSelectionRange(3,3);"
                   "window.preeditField=$('prompt');$('prompt').dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true,data:''}))")
        self.b.expect("promptComposing&&document.activeElement===$('prompt')&&$('prompt').value==="+json.dumps(RAW),
                      "uncommitted preedit state on original raw editor")

    def still_preedit(self,condition):
        self.b.expect(condition+"&&promptComposing&&document.activeElement===$('prompt')&&window.preeditField===$('prompt')&&"
                      "$('prompt').value==="+json.dumps(RAW)+"&&$('prompt').selectionStart===3",
                      "exact receipt replaced the still-composing original editor, raw or caret")
        self.b.act("$('prompt').dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'后续'}));"
                   "$('prompt').value="+json.dumps(RAW+"后续编辑")+";$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        self.b.expect("$('prompt').value==="+json.dumps(RAW+"后续编辑")+"&&!promptComposing",
                      "following committed edit did not remain unsent")

    def assert_saved(self,posts,checks,receipts,*,read=False):
        self.assertEqual([path for path,_ in posts],[ROUTE])
        self.assertEqual([s for s,_ in receipts],[200])
        thread=receipts[0][1]["thread"]["id"]
        op=posts[0][1]["operation_id"]
        epoch=posts[0][1]["epoch"]
        self.assertEqual(checks,[ROUTE+"/"+epoch+"/"+op] if read else [])
        history=self.srv.assistant.store.history(thread)
        self.assertEqual([m["role"] for m in history],["user","assistant"])
        self.assertEqual(history[0]["text"],RAW.strip())

    def test_direct_atomic_receipt_preserves_next_preedit_when_binding_exact_new_thread(self):
        self.draft()
        with self.wire(hold=True) as (posts,checks,receipts,arrived,release):
            self.start();self.held(arrived)
            self.preedit()
            thread=receipts[0][1]["thread"]["id"]
            release.set()
            self.still_preedit("active==="+json.dumps(thread)+"&&!sending&&firstOfflinePending===null&&"
                               "$('messages').textContent.includes("+json.dumps(RAW.strip())+")")
            self.assert_saved(posts,checks,receipts)

    def recovery(self,*,navigate):
        old=None
        if navigate:
            old=self.api.request(BASE+"/threads",{"title":"既有同名对话"})["id"]
            self.poll();self.choose(old)
            self.b.act("$('newDraft').click()")
            self.b.expect("active===null&&unboundDraft","explicit new composer")
        self.draft()
        with self.wire(hold=True,alter=lambda status,body:(503,{"error":"synthetic lost exact receipt"})) as (posts,checks,receipts,arrived,release):
            self.start();self.held(arrived);release.set()
            self.b.expect("active===null&&!sending&&!!firstOfflinePending&&!$('firstOfflineCheck').disabled","unknown first receipt retained")
            if navigate:self.choose(old)
            entered,release_read=Event(),Event()
            original=Handler.reply
            def hold_get(handler,status,body,html=False):
                if handler.server is self.srv and handler.command=="GET" and handler.path.startswith(ROUTE+"/") and status==200:
                    entered.set()
                    if not release_read.wait(15):raise AssertionError("exact GET not released")
                return original(handler,status,body,html)
            with patch.object(Handler,"reply",hold_get):
                try:
                    self.b.act("$('firstOfflineCheck').click()")
                    self.held(entered)
                    if navigate:
                        self.b.act("$('newDraft').click()")
                        self.b.expect("active===null&&unboundDraft","intentional new composer restored before old read returns")
                    self.preedit()
                    thread=receipts[0][1]["thread"]["id"]
                    release_read.set()
                    if navigate:
                        self.still_preedit("active===null&&!firstOfflinePending&&unboundDraft.choiceRequired&&state.autoCreateUnconfirmed&&"
                                           "$('send').disabled&&!$('messages').querySelector('.human')")
                        self.assertEqual(self.srv.assistant.store.history(old),[])
                    else:
                        self.still_preedit("active==="+json.dumps(thread)+"&&!firstOfflinePending&&$('messages').textContent.includes("+json.dumps(RAW.strip())+")")
                finally:release_read.set()
            self.assert_saved(posts,checks,receipts,read=True)

    def test_manual_exact_readback_binds_new_thread_without_destroying_preedit(self):
        self.recovery(navigate=False)

    def test_late_readback_does_not_clear_preedit_in_reopened_unbound_draft(self):
        self.recovery(navigate=True)


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="FirstOfflineIME",verbosity=2)
