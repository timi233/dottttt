"""Edit the exact ordinary saved memory with a real multiline WebKit control."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_memory_edit_correction_webkit import prompt_responses
from evidence.browser.check_task_link_receipt_webkit import press_return


class MultilineEditor(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open

    def test_duplicate_multiline_exact_save_enter_and_safe_abandon(self):
        old = "给自己\n第一行\n\n最后一行"
        target, twin = [self.api.request(fx.ROUTE, {"text": old}) for _ in range(2)]
        self.poll()
        self.open()
        pick = "document.querySelector('#memory li[data-memory-id=\""+target["id"]+"\"]')"
        self.b.act("$('prompt').value='未发草稿'; $('memText').value='未保存的新记忆'")
        handle, writes = AssistantAPI.handle, []
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant and method == "POST":
                writes.append((path, payload))
            return handle(service, method, path, payload)
        with patch.object(AssistantAPI, "handle", observe):
            # Baseline standard prompt is a single-line input; cancel that
            # dialog instead of accepting a silently flattened value.
            with prompt_responses(self.b, [None]):
                self.b.act(pick+".querySelector('button').click()")
            self.b.expect("document.activeElement.tagName==='TEXTAREA' && document.activeElement.closest('#memory li')==="+pick,
                          "editing a saved multiline note did not focus a multiline editor on the exact card")
            self.b.act("window.ed=document.activeElement")
            self.b.expect("ed.value==="+json.dumps(old), "original line breaks retained")
            self.b.act("ed.setSelectionRange(ed.value.length,ed.value.length)")
            press_return(self.b.view)
            self.b.expect("ed.value==="+json.dumps(old+"\n")+"&&document.activeElement===ed", "Enter inserts newline without saving")
            self.b.act(pick+".querySelector('[data-memory-cancel]').click()")
            self.b.expect("!ed.isConnected && document.activeElement==="+pick+".querySelector('button')","cancel restores exact edit button")
            self.assertEqual(writes, [])
            self.b.act(pick+".querySelector('button').click();window.ed=document.activeElement;ed.value=' '")
            self.b.act(pick+".querySelector('[data-memory-save]').click()")
            self.b.expect("ed.isConnected && document.activeElement===ed && ed.value===' '", "invalid remains editable")
            self.assertEqual(writes, [])
            self.b.act("ed.value='只在本页'; $('memFilter').value='无此项';$('memFilter').dispatchEvent(new Event('input'))")
            self.b.expect("!ed.isConnected", "filtered card must not expose its editor")
            self.b.act("$('memFilterClear').click()")
            self.b.expect("ed.isConnected && ed.value==='只在本页' && ed.closest('li')==="+pick,
                          "filtering discarded an edit without an explicit cancel")
            self.b.act(pick+".querySelector('[data-memory-cancel]').click();"+
                       pick+".querySelector('button').click();window.ed=document.activeElement")
            self.b.expect("ed.value==="+json.dumps(old),"explicitly discarded edit reappeared")
            new = "第二版\n\n  保留内部缩进\n最后"
            self.b.act("ed.value="+json.dumps(new)+";"+pick+".querySelector('[data-memory-save]').click()")
            self.b.expect("$('notice').textContent.includes('记忆已更新')","explicit save finished")
            self.b.expect("$('prompt').value==='未发草稿' && $('memText').value==='未保存的新记忆'", "unrelated drafts untouched")
            self.assertEqual(writes, [(fx.ROUTE, {"id": target["id"], "text": new,
                "if_match": memory_match(target["id"], old), "epoch":self.srv.assistant._memory_create_epoch})])
            self.assertEqual(self.api.request(BASE)["memory"], [twin, {**target, "text":new}])

    def test_single_line_can_expand_and_cancel_without_modifying_it(self):
        row = self.api.request(fx.ROUTE, {"text":"单行旧记忆"})
        self.poll()
        self.open()
        self.b.act("Array.from($('memory').querySelectorAll('button')).find(b=>b.textContent==='多行编辑')?.click()")
        self.b.expect("document.activeElement.matches('#memory textarea') && document.activeElement.value==='单行旧记忆'",
                      "existing single line has an explicit multiline entry")
        self.b.act("document.activeElement.value='新草稿\\n两行';$('memory').querySelector('[data-memory-cancel]').click()")
        self.assertEqual(self.api.request(BASE)["memory"], [row])


if __name__ == "__main__":
    unittest.main()
