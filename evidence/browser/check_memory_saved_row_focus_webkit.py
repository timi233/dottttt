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
