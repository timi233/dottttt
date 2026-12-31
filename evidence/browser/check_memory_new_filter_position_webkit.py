"""A different memory search opens at its first result, not halfway through the old page."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_workbench_result_keyboard_webkit import keypress


class MemoryFilterReading(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open
    rows = fx.OrdinaryMemoryFilter.rows

    def test_changed_filter_shows_first_result_without_losing_drafts(self):
        notes = []
        for title in ('a 西馆旧址', 'b 南馆旧址', 'a 西馆新址', 'b 南馆新址'):
            text = title + '\n' + '\n'.join(f'合成记录第 {i} 行：只用于测试' for i in range(42))
            notes.append(self.api.request(fx.ROUTE, {'text': text}))
        self.poll(); self.open()
        b = self.b
        b.act("window.list=$('memory');window.filter=$('memFilter');"
              "$('prompt').value='独立聊天草稿';$('memText').value='未保存新记忆';filter.focus()")
        wire = []
        handle = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                wire.append((method, path))
            return handle(service, method, path, payload)
        with patch.object(AssistantAPI, 'handle', observe):
            keypress(b, ord('a'))
            self.rows([notes[2]['id'], notes[0]['id']])
            b.act("window.card=list.firstElementChild;card.querySelector('button').click();"
                  "window.editor=card.querySelector('textarea');editor.value='修订中：𠮷\\n不要丢';"
                  "editor.setSelectionRange(1,5,'backward');list.focus()")
            keypress(b, 0xff57)  # End, at the bottom of the older 'a' result.
            b.expect("list.scrollTop>list.clientHeight && document.activeElement===list",
                     "fixture did not actually read to the end of two long search results")
            b.act("filter.focus();filter.select()")
            keypress(b, ord('b'))
            self.rows([notes[3]['id'], notes[1]['id']])
            b.expect("list.scrollTop<=1 && list.firstElementChild.getBoundingClientRect().top>="
                     "list.getBoundingClientRect().top-1",
                     "new search hid the beginning of its newest result below the old reading position")
            b.expect("list.firstElementChild.querySelector('p').textContent===" + json.dumps(notes[3]['text']) +
                     " && document.activeElement===filter && !editor.isConnected",
                     "filter should not rewrite the note, move to a button or leave hidden edits actionable")
            b.act("list.focus()")
            keypress(b, 0xff57)
            b.expect("list.scrollTop>list.clientHeight", "could not read new results to the end")
            self.assertEqual(wire, [], 'reading/searching requested data')
            self.poll()  # An ordinary background overview is not a new search.
            b.expect("list.scrollTop>list.clientHeight && document.activeElement===list",
                     "unchanged background refresh reset a deliberate reading position")
            self.assertTrue(all(method == 'GET' for method, _ in wire)); wire.clear()
            b.act("$('memFilterClear').click()")
            self.rows([r['id'] for r in reversed(notes)])
            b.expect("list.scrollTop<=1 && editor.isConnected && editor.value==='修订中：𠮷\\n不要丢' && "
                     "editor.selectionStart===1 && editor.selectionEnd===5 && editor.selectionDirection==='backward' && "
                     "$('prompt').value==='独立聊天草稿' && $('memText').value==='未保存新记忆' && "
                     "document.activeElement===filter", "clearing did not return to first result with all drafts intact")
            self.assertEqual(wire, [])
        self.assertEqual(self.api.request(BASE)['memory'], list(reversed(notes)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
