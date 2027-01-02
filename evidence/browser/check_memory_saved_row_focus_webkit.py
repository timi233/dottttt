"""An explicit keyboard edit returns to the saved note, not the first control on the page."""
import json
from threading import Event
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser import test_dashboard_poll_receipt_webkit as dash
from server import Handler


class SavedMemoryFocus(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open
    held = dash.DashboardPollWebKit.held

    def test_select_all_on_returned_note_copies_only_its_saved_body(self):
        from ctypes import CDLL, c_char_p, c_void_p
        from evidence.mobile.run_webkit_relay_draft import bind

        base = '合成行程\n东门'
        target = self.api.request(fx.ROUTE, {'text': base})
        self.api.request(fx.ROUTE, {'text': '另一条不应复制的记忆'})
        self.poll(); self.open()
        b = self.b
        body = '合成行程\n西门  𠮷'
        b.act("window.card=()=>document.querySelector('#memory [data-memory-id=\"" + target['id'] +
              "\"]');$('prompt').value='尚未发送的聊天';$('prompt').setSelectionRange(1,3,'backward');"
              "card().querySelector('button').focus()")
        keypress(b, 0xff0d)
        b.act("card().querySelector('textarea').value=" + json.dumps(body) +
              ";card().querySelector('[data-memory-save]').focus()")
        keypress(b, 0xff0d)
        b.expect("document.activeElement===card() && card().querySelector('p').textContent===" +
                 json.dumps(body), 'save did not return to the exact updated record')
        hits = []
        original = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant: hits.append((method, path))
            return original(service, method, path, payload)
        with patch.object(AssistantAPI, 'handle', observe):
            keypress(b, ord('a'), modifier=0xffe3)
            b.expect("getSelection().rangeCount===1 && card().querySelector('p').contains("
                     "getSelection().getRangeAt(0).commonAncestorContainer) && getSelection().toString()===" +
                     json.dumps(body), 'Select All after saving a memory included unrelated page text')
            edit = bind(CDLL('libwebkit2gtk-4.1.so.0'), 'webkit_web_view_execute_editing_command',
                        None, c_void_p, c_char_p)
            edit(b.view, b'Copy')
            b.act("$('memText').focus()")
            edit(b.view, b'Paste')
            b.expect("$('memText').value===" + json.dumps(body) +
                     " && $('prompt').value==='尚未发送的聊天' && $('prompt').selectionStart===1 && "
                     "$('prompt').selectionEnd===3 && $('prompt').selectionDirection==='backward'",
                     'clipboard text or independent chat draft changed')
            b.act("card().querySelector('button').click();window.inner=card().querySelector('textarea');"
                  "inner.value='未保存的不同正文';inner.setSelectionRange(1,2)")
            keypress(b, ord('a'), modifier=0xffe3)
            b.expect("document.activeElement===inner && inner.selectionStart===0 && "
                     "inner.selectionEnd===inner.value.length", 'inner editor lost native Select All')
            self.assertEqual(hits, [], 'local reading or copying contacted the service')

    def test_explicit_save_returns_to_its_note_but_does_not_reclaim_focus(self):
        old = '周末\n问清地点'
        target, twin = [self.api.request(fx.ROUTE, {'text': old}) for _ in range(2)]
        self.poll(); self.open()
        b=self.b
        b.act("window.card=()=>document.querySelector('#memory [data-memory-id=\""+target['id']+"\"]');"
              "$('memText').value='还没保存的新记忆';$('prompt').value='独立聊天草稿'")
        wire=[]
        handle = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant and method=='POST': wire.append((path,payload))
            return handle(service,method,path,payload)
        def edit(text):
            b.act("card().querySelector('button').focus()"); keypress(b,0xff0d)
            b.expect("document.activeElement===card().querySelector('textarea')","keyboard edit not open")
            b.act("card().querySelector('textarea').value="+json.dumps(text)+";"
                  "card().querySelector('[data-memory-save]').focus()")
            keypress(b,0xff0d)
        with patch.object(AssistantAPI,'handle',observe):
            edit('周末\n北馆')
            b.expect("$('notice').textContent.includes('记忆已更新') && card().querySelector('p').textContent==='周末\\n北馆'",
                     'successful edit receipt missing')
            b.expect("document.activeElement===card()",
                     'saved correction lost the exact passive row; keyboard review must not restart at the page or a sibling')
            keypress(b,0xff09)
            b.expect("document.activeElement===card().querySelector('button')","next Tab did not enter the same note")
            entered,release=Event(),Event()
            reply=Handler.reply
            def delayed(handler,status,body,html=False):
                if handler.server is self.srv and handler.command=='POST' and handler.path==fx.ROUTE:
                    entered.set()
                    if not release.wait(18): raise AssertionError('held response was not released')
                return reply(handler,status,body,html)
            with patch.object(Handler,'reply',delayed):
                try:
                    edit('周末\n改到东馆')
                    self.held(entered)
                    b.act("$('prompt').focus();$('prompt').setSelectionRange(1,3,'backward')")
                finally:
                    release.set()
                b.expect("card().querySelector('p').textContent==='周末\\n改到东馆' && !card().querySelector('button').disabled",
                         'second correction did not settle')
            b.expect("document.activeElement===$('prompt') && $('prompt').value==='独立聊天草稿' && "
                     "$('prompt').selectionStart===1 && $('prompt').selectionEnd===3 && $('prompt').selectionDirection==='backward' && "
                     "$('memText').value==='还没保存的新记忆'","late receipt stole a draft or its selection")
        self.assertEqual([(p,v['id'],v['text']) for p,v in wire],
                         [(fx.ROUTE,target['id'],t) for t in ['周末\n北馆','周末\n改到东馆']])
        self.assertEqual(self.api.request(BASE)['memory'],[twin,{**target,'text':'周末\n改到东馆'}])


if __name__=='__main__':
    unittest.main(verbosity=2)
