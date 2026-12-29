"""Read a saved multiline note using a phrase that crosses its line boundaries."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from evidence.browser import test_ordinary_memory_filter_webkit as fx


class SavedNoteLineSearch(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    open = fx.OrdinaryMemoryFilter.open
    poll = fx.OrdinaryMemoryFilter.poll
    find = fx.OrdinaryMemoryFilter.find
    rows = fx.OrdinaryMemoryFilter.rows

    def test_local_phrase_selects_exact_saved_cards_without_flattening_them(self):
        common = '出行记录\n' + '相同的长说明。' * 100 + '\n预约：[A.*]\n\n'
        text = common + '  北门\t Desk'
        other = common + '  南门 Desk'
        first, sibling, second = [self.api.request(fx.ROUTE, {"text": value})
                                  for value in (text, other, text)]
        self.poll()
        self.open()
        expected = self.api.request('/api/assistant')['memory']
        ids = [second['id'], first['id']]
        wire = []
        original = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                wire.append((method, path))
            return original(service, method, path, payload)

        with patch.object(AssistantAPI, 'handle', observe):
            self.b.act("$('prompt').value='聊天草稿';$('memText').value='新记忆草稿';"
                       "window.row=$('memory').firstElementChild;"
                       "row.querySelector('button').click();"
                       "window.edit=row.querySelector('textarea');edit.value='编辑中';"
                       "edit.setSelectionRange(1,2)")
            self.find('[a.*]   北门 desk')
            self.rows(ids)
            self.b.expect("row===$('memory').firstElementChild && edit.isConnected && "
                          "edit.value==='编辑中' && edit.selectionStart===1 && edit.selectionEnd===2 && "
                          "document.activeElement===$('memFilter')",
                          "matching edit, cursor or filter focus was replaced")
            self.b.expect("Array.from($('memory').children).every(card=>"
                          "card.querySelector('p').textContent===" + json.dumps(text) +
                          " && getComputedStyle(card.querySelector('p')).whiteSpace==='pre-wrap') && "
                          "Array.from($('memory').querySelectorAll('[data-memory-origin]'),x=>"
                          "x.textContent.split(' · ')[0]).join('|')==='同文记忆 2 / 2|同文记忆 1 / 2'",
                          "original multiline body or duplicate sequence changed")
            self.find('预约：[a.*] 南门')
            self.rows([sibling['id']])
            self.find('预约： 日期 南门')
            self.rows([])
            self.find('[abcd] 北门')
            self.rows([])
            self.b.act("$('memFilterClear').click()")
            self.rows([second['id'], sibling['id'], first['id']])
            self.b.expect("$('prompt').value==='聊天草稿' && $('memText').value==='新记忆草稿' && "
                          "document.activeElement===$('memFilter')", "unrelated drafts or focus lost")
            self.assertEqual(wire, [])
        self.assertEqual(self.api.request('/api/assistant')['memory'], expected)


if __name__ == '__main__':
    unittest.main()
