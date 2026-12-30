"""The edit and delete decision points identify a duplicate, not just its text."""
from ctypes import CDLL, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_memory_edit_correction_webkit import prompt_responses
from evidence.mobile.run_webkit_relay_draft import bind


class DuplicateEditIdentity(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open

    def test_same_long_text_keeps_its_identity_at_each_decision(self):
        old = '合成备忘：' + '按原顺序复核再登记。' * 75
        notes = [self.api.request(fx.ROUTE, {'text': old}) for _ in range(2)]
        self.poll(); self.open()
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        http = []
        handle = AssistantAPI.handle
        def observe(srv, method, path, payload=None):
            if srv is self.srv.assistant:
                http.append((method, path, payload))
            return handle(srv, method, path, payload)
        for width in (320, 1160):
            resize(win, width, 740)
            self.b.expect(f"innerWidth==={width}", "actual width not reached")
            for index,row in enumerate(notes):
                cue = f'同文记忆 {index+1} / 2'
                self.b.act("window.card=document.querySelector('#memory li[data-memory-id=\""+row['id']+"\"]');"
                           "$('memText').value='未保存的记忆';$('prompt').value='未发送的文字'")
                with patch.object(AssistantAPI, 'handle', observe):
                    with prompt_responses(self.b, [" ",None]) as dialogs:
                        self.b.act("window.prompted=false;card.querySelector('button').click();window.prompted=true")
                        self.b.expect("window.prompted", "edit dialogs not closed")
                    self.assertEqual([d[2] for d in dialogs], [old,' '])
                    self.assertTrue(all(cue in d[1] for d in dialogs),
                                    'two identical notes cannot be distinguished at the edit decision')
                    # Capture the exact actual WebKit confirmation and cancel it.
                    with prompt_responses(self.b, []) as confirm:
                        self.b.act("window.confirmed=false;card.querySelector('.danger').click();window.confirmed=true")
                        self.b.expect("window.confirmed", "confirmation dialog not closed")
                    self.assertEqual(len(confirm), 1)
                    self.assertEqual(confirm[0][0], 1)
                    self.assertIn(cue, confirm[0][1].split(old)[0])
                    self.assertTrue(confirm[0][1].endswith(old))
                    self.b.act("[...card.querySelectorAll('button')].find(b=>b.textContent==='多行编辑').click();"
                               "window.draft=card.querySelector('textarea');draft.value='仍在编辑的草稿';"
                               "draft.setSelectionRange(2,5)")
                    self.b.expect("document.activeElement===draft && draft.labels[0].innerText.includes("+json.dumps(cue)+")",
                                  "inline editor has no visible identity for the current note")
                    self.b.expect("!draft.labels[0].textContent.includes(card.dataset.memoryId)",
                                  "internal identifier exposed")
                    self.b.act("card.querySelector('[data-memory-cancel]').click()")
                    self.b.expect("!draft.isConnected && $('memText').value==='未保存的记忆' && $('prompt').value==='未发送的文字'",
                                  'unrelated drafts changed')
        self.assertEqual(http, [])
        self.assertEqual(self.api.request(BASE)['memory'], list(reversed(notes)))
        # An externally saved third twin updates the visible denominator;
        # no re-opening the editor or replacing an unsaved selection.
        self.b.act("[...card.querySelectorAll('button')].find(b=>b.textContent==='多行编辑').click();"
                   "window.draft=card.querySelector('textarea');draft.value='未提交的正文';draft.setSelectionRange(1,4)")
        third = self.api.request(fx.ROUTE, {'text': old})
        with patch.object(AssistantAPI, 'handle', observe):
            self.poll()
            self.b.expect("document.activeElement===draft && draft.labels[0].innerText.includes('同文记忆 2 / 3') && "
                          "draft.value==='未提交的正文' && draft.selectionStart===1 && draft.selectionEnd===4",
                          "background overview lost the exact live editor or its current duplicate label")
        self.assertEqual([(m,p) for m,p,_ in http], [('GET', BASE)])
        self.assertEqual(self.api.request(BASE)['memory'], [third,*reversed(notes)])

if __name__ == '__main__':
    unittest.main()
