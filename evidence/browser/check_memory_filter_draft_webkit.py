"""A local lookup must not discard an unsaved edit or carry it onto a changed record."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_ordinary_memory_filter_webkit as fx


class MemoryFilterDraft(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open
    find = fx.OrdinaryMemoryFilter.find
    rows = fx.OrdinaryMemoryFilter.rows

    def start_edit(self, row, text):
        self.b.act("window.c=document.querySelector('#memory [data-memory-id=\"" + row["id"] +
                   "\"]');c.querySelector('button').click();window.e=c.querySelector('textarea');"
                   "e.value=" + json.dumps(text) + ";e.dispatchEvent(new Event('input',{bubbles:true}));"
                   "e.setSelectionRange(1,5,'backward');$('memText').value='独立新增草稿';")
        self.b.expect("document.activeElement===e && e.selectionDirection==='backward'", "no active exact editor")

    def test_compare_other_note_then_continue_exact_unsaved_edit(self):
        old, draft = "北馆\n周末取件", "取件🐸\n下午四点"
        target, twin = [self.api.request(fx.ROUTE, {"text": old}) for _ in range(2)]
        other = self.api.request(fx.ROUTE, {"text": "西馆\n五点关门"})
        self.poll(); self.open(); self.start_edit(target, draft)
        http = []
        handle = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                http.append((method, path, payload))
            return handle(service, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            self.find("西馆"); self.rows([other["id"]])
            self.b.expect("!e.isConnected && !$('memory').textContent.includes('下午四点')",
                          "a filtered draft remains on the page")
            self.find("没有匹配的合成词"); self.rows([])
            self.b.act("$('memFilterClear').click()")
            self.rows([other["id"], twin["id"], target["id"]])
            self.b.expect("e.isConnected && e.value===" + json.dumps(draft) +
                          " && e.selectionStart===1 && e.selectionEnd===5 && e.selectionDirection==='backward' && "
                          "document.activeElement===$('memFilter') && $('memText').value==='独立新增草稿'",
                          "filtering to compare notes dropped the exact unsaved text or its selection")
            self.find("西馆"); self.rows([other["id"]])
            self.b.expect("$('memFilterCount').innerText.includes('1 条未保存的编辑')", "hidden draft has no recovery cue")
            self.assertEqual(http, [], "local comparison wrote or read remote state")
            self.poll()
            self.b.act("$('memFilterClear').click()")
            self.b.expect("e.isConnected && c.querySelector('[data-memory-editor-heading]').innerText.includes('1 / 2')",
                          "polling moved or discarded the local edit")
            self.b.act("c.querySelector('[data-memory-save]').click()")
            self.b.expect("$('notice').textContent.includes('记忆已更新')", "explicit save did not complete")
            self.assertEqual([(p,v) for m,p,v in http if m == "POST"],[(fx.ROUTE, {
                "id": target["id"],"text": draft,"if_match": memory_match(target["id"], old),
                "epoch": self.srv.assistant._memory_create_epoch})])
        self.assertEqual(self.api.request(BASE)["memory"], [other, twin, {**target, "text": draft}])

    def test_external_change_while_hidden_retires_draft_only_for_old_row(self):
        target = self.api.request(fx.ROUTE, {"text": "北馆\n初稿"})
        self.poll(); self.open(); self.start_edit(target, "不应带到另一版的本地编辑")
        self.find("无匹配"); self.rows([])
        changed = self.api.request(fx.ROUTE, {"id": target["id"], "text":"北馆\n改版",
                                   "if_match": memory_match(target["id"], target["text"]),
                                   "epoch":self.srv.assistant._memory_create_epoch})
        self.poll()
        self.b.act("$('memFilterClear').click()")
        self.rows([target["id"]])
        self.b.expect("!e.isConnected && !$('memory').querySelector('textarea') && "
                      "!$('memFilterCount').innerText.includes('未保存的编辑') && $('memory').innerText.includes('改版')",
                      "stale draft attached to a different record version")
        self.assertEqual(self.api.request(BASE)["memory"], [changed])


if __name__ == "__main__":
    unittest.main(verbosity=2)
