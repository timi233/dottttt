"""Chat -> original attachment in a separate real WebKit view, loopback only."""
from contextlib import contextmanager
from copy import copy
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_ulong, c_void_p
import json
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser import check_inline_evidence_refresh_webkit as inline
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


@contextmanager
def target_window(parent):
    """Honor WebKit's native create signal; do not rewrite links or open a URL."""
    wk = CDLL("libwebkit2gtk-4.1.so.0")
    gtk = CDLL("libgtk-3.so.0")
    obj = CDLL("libgobject-2.0.so.0")
    ptr = c_void_p
    children = []
    windows = []

    @CFUNCTYPE(ptr, ptr, ptr, ptr)
    def create(view, _action, _data):
        child = copy(parent)
        child.view = bind(wk, "webkit_web_view_new_with_related_view", ptr, ptr)(view)
        window = bind(gtk, "gtk_window_new", ptr, c_int)(0)
        windows.append(window)
        bind(gtk, "gtk_window_set_default_size", None, ptr, c_int, c_int)(window, 390, 844)
        bind(gtk, "gtk_container_add", None, ptr, ptr)(window, child.view)
        bind(gtk, "gtk_widget_show_all", None, ptr)(window)
        children.append(child)
        return child.view

    handle = bind(obj, "g_signal_connect_data", c_ulong, ptr, c_char_p, ptr, ptr, ptr, c_int)(
        parent.view, b"create", create, None, None, 0)
    try:
        yield children
    finally:
        bind(obj, "g_signal_handler_disconnect", None, ptr, c_ulong)(parent.view, handle)
        for window in windows:
            bind(gtk, "gtk_widget_destroy", None, ptr)(window)
        parent.spin(.05)


class InlineSourceDraft(TestCase):
    setUp = inline.InlineEvidenceRefresh.setUp
    create_batch = inline.InlineEvidenceRefresh.create_batch
    choose = inline.InlineEvidenceRefresh.choose
    observe = inline.InlineEvidenceRefresh.observe
    poll = inline.InlineEvidenceRefresh.poll
    assert_single_batch = inline.InlineEvidenceRefresh.assert_single_batch

    def test_exact_original_does_not_navigate_away_from_two_unsent_drafts(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        a, other, task, items = self.create_batch()
        # Park B's draft, then use A's genuine completed inline attachment card.
        self.choose(other)
        self.b.act("const pick=new DataTransfer();pick.items.add(new File(['private unsent file'], '未寄出.txt'));"
                   "$('prompt').value='另一条未发送';$('prompt').dispatchEvent(new Event('input'));"
                   "filePickerThread=active;$('chatFilePicker').files=pick.files;"
                   "$('chatFilePicker').dispatchEvent(new Event('change'))")
        self.b.expect("document.querySelectorAll('#chatFiles li').length===1",
                      "unsent attachment was not staged in the other conversation")
        self.choose(a)
        self.b.expect("$('prompt').value===" + json.dumps(inline.DRAFT), "wrong draft before handoff")
        draft = "待核对，未发送  \n  下一段"
        scope = '[data-inline-batch="' + task + '"]'
        link = "document.querySelector(" + json.dumps(scope+' a[href="/#task='+task+'"]') + ")"
        self.b.act("$('prompt').value=" + json.dumps(draft) + ";$('prompt').dispatchEvent(new Event('input'));"
                   "$('prompt').setSelectionRange(2,6);window.savedComposer=$('prompt');"+link+".focus()")
        self.b.expect("document.activeElement==="+link, "actual original link not keyboard-focused")
        with self.observe() as events, target_window(self.b) as children:
            press_return(self.b.view)
            deadline = monotonic()+3
            while not children and monotonic()<deadline:
                self.b.spin(.03)
            if not children:
                # On the known old layout this is the ordinary user route back
                # (not a forced reload / removal of the browser's back cache).
                self.b.expect(f"location.hash==='#task={task}'&&!!document.querySelector('#mobileAssistantLink')",
                              "neither original task page nor separate view opened")
                self.b.act("document.querySelector('#mobileAssistantLink').click()")
                self.b.expect("location.pathname==='/assistant'&&window.testPoll&&state.ready",
                              "existing Workbench return-to-chat link did not load")
                self.choose(a)
                self.b.expect("$('prompt').value===''", "unexpected draft after old same-tab return")
                self.fail("Original handoff navigated chat away; Workbench return erased unsent draft.")
            self.assertEqual(len(children),1)
            wb = children[0]
            wb.expect(f"location.hash==='#task={task}'&&window.opener===null&&selected==='{task}'&&"
                      "!el('result').hidden&&el('sourcePreview').hidden",
                      "separate exact task/no-opener page did not load")
            self.assertEqual([e for e in events if e[0]=='POST'], [])
            wb.act("el('hashes').open=true;el('sources').querySelectorAll('button')[1].focus()")
            wb.expect("document.activeElement===el('sources').querySelectorAll('button')[1]",
                      "same-named second original not selected")
            press_return(wb.view)
            wb.expect("el('sourceBody').textContent==="+json.dumps(items[1][1].decode()),
                      "wrong bytes for explicit second same-named original")
            self.assertEqual([e for e in events if e[0]=='POST'],
                             [('POST', '/api/tasks/'+task+'/sources/1', 200)])
            self.b.expect("location.pathname==='/assistant'&&window.savedComposer===$('prompt')&&active==="+
                          json.dumps(a)+"&&$('prompt').value==="+json.dumps(draft)+
                          "&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===6",
                          "source handoff rewrote original composer, selection, or thread")
        self.b.expect("document.activeElement==="+link, "source close did not return focus to original trigger")
        self.b.act("$('prompt').focus()")
        self.b.expect("document.activeElement===$('prompt')&&$('prompt').value==="+json.dumps(draft)+
                      "&&$('prompt').selectionStart===2&&$('prompt').selectionEnd===6",
                      "return to typing lost text or selection")
        self.choose(other)
        self.b.expect("$('prompt').value==='另一条未发送'&&$('linkedTaskTray').hidden&&"
                      "$('chatFiles').textContent.includes('未寄出.txt')&&chatFileDraft()?.files.length===1",
                      "same-title other draft or its isolation lost")
        self.choose(a)
        self.b.expect("$('prompt').value==="+json.dumps(draft), "return to original conversation lost draft")
        self.b.expect("!JSON.stringify({...sessionStorage,...localStorage}).includes('待核对，未发送')&&"
                      "!JSON.stringify({...sessionStorage,...localStorage}).includes('未寄出.txt')",
                      "private composer or parked attachment metadata persisted in browser storage")
        self.assert_single_batch(a,other,task,items)
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2)
