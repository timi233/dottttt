"""Ordinary memory editor: a corrected draft must not still announce the old error."""
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_workbench_result_keyboard_webkit import keypress


class MemoryCorrectionFeedback(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    poll = fx.OrdinaryMemoryFilter.poll
    open = fx.OrdinaryMemoryFilter.open

    def test_invisible_replacement_cannot_erase_visible_note(self):
        old = "合成行程\n去北馆"
        note = self.api.request(fx.ROUTE, {"text": old})
        self.poll(); self.open()
        b = self.b
        b.act("window.card=()=>document.querySelector('#memory [data-memory-id=\"" + note['id'] +
              "\"]');card().querySelector('button').click();window.editor=card().querySelector('textarea');"
              "window.bad=' \u200b\u200d\ufe0f ';editor.value=bad;card().querySelector('[data-memory-save]').click()")
        b.expect("card().contains(editor) && editor.value===bad && document.activeElement===editor && "
                 "editor.getAttribute('aria-invalid')==='true' && document.getElementById(editor.getAttribute('aria-describedby')).textContent.includes('可见')",
                 "an invisible replacement must stay local and correctable instead of erasing a note")
        self.assertEqual(self.api.request(BASE)["memory"], [note])
        corrected = "去西馆\n👩‍🔧  取件"
        b.act("editor.value=" + json.dumps(corrected) + ";editor.dispatchEvent(new Event('input',{bubbles:true}))")
        b.expect("editor.getAttribute('aria-invalid')!=='true' && document.getElementById(editor.getAttribute('aria-describedby')).textContent.includes('尚未保存')",
                 "visible content containing a joiner must remain valid")
        self.assertEqual(self.api.request(BASE)["memory"], [note])
        b.act("card().querySelector('[data-memory-save]').click()")
        b.expect("card().querySelector('p').textContent===" + json.dumps(corrected), "corrected note changed")
        self.assertEqual(self.api.request(BASE)["memory"], [{**note, "text": corrected}])

    def test_typed_correction_updates_only_exact_editor_before_explicit_save(self):
        old = "合成同文\n北馆"
        target, twin = [self.api.request(fx.ROUTE, {"text": old}) for _ in range(2)]
        self.poll()
        self.open()
        card = "document.querySelector('#memory [data-memory-id=" + json.dumps(target["id"]) + "]')"
        self.b.act("window.c=" + card + ";$('prompt').value='两行聊天草稿\\n不送出';"
                   "$('prompt').setSelectionRange(1,4,'backward');$('memText').value='另一个新增草稿'")
        http = []
        handle = AssistantAPI.handle

        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                http.append((method, path, payload))
            return handle(service, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            self.b.act("c.querySelector('button').click();window.f=c.querySelector('textarea');"
                       "window.statusNode=document.getElementById(f.getAttribute('aria-describedby'));"
                       "window.fits='甲'.repeat(2045)+'🐸\\n乙';window.raw='  '+fits+'AB  ';"
                       "f.value=raw;c.querySelector('[data-memory-save]').click()")
            self.b.expect("document.activeElement===f&&statusNode.textContent.includes('2050')",
                          "initial failure must count trimmed Unicode characters")
            self.b.act("f.setSelectionRange(raw.length-2,raw.length-2)")
            keypress(self.b, 0xff08)  # Real BackSpace, first removes B.
            self.b.expect("f.value==='  '+fits+'A  ' && f.getAttribute('aria-invalid')==='true' && "
                          "statusNode.textContent.includes('2049')",
                          "remaining error no longer describes the actual Unicode draft")
            keypress(self.b, 0xff08)
            self.b.expect("f.value==='  '+fits+'  ' && f.selectionStart===2+fits.length && "
                          "f.selectionEnd===f.selectionStart", "correction lost raw spaces, cursor or emoji")
            self.b.expect("!statusNode.textContent.includes('2050')",
                             "corrected 2048-character draft still announces its old 2050-character error")
            self.b.expect("f.getAttribute('aria-invalid')!=='true' && "
                          "f.getAttribute('aria-describedby')===statusNode.id && statusNode.id && "
                          "statusNode.textContent.includes('尚未保存') && document.activeElement===f",
                          "corrected pending draft did not retire its accessible validation error")
            self.assertEqual(http, [], "correcting the draft must not fetch, save or send")
            self.b.act("c.querySelector('[data-memory-save]').click()")
            self.b.expect("$('notice').textContent.includes('记忆已更新')", "explicit save did not complete")
            self.b.expect("$('prompt').value==='两行聊天草稿\\n不送出' && $('prompt').selectionStart===1 && "
                          "$('prompt').selectionEnd===4 && $('prompt').selectionDirection==='backward' && "
                          "$('memText').value==='另一个新增草稿'", "other draft or its selection changed")
            fitted = "甲" * 2045 + "🐸\n乙"
            writes = [(p, v) for m, p, v in http if m == "POST"]
            self.assertEqual(writes, [(fx.ROUTE, {"id": target["id"], "text": fitted,
                              "if_match": memory_match(target["id"], old),
                              "epoch": self.srv.assistant._memory_create_epoch})])
        self.assertEqual(self.api.request(BASE)["memory"], [twin, {**target, "text": fitted}])


if __name__ == "__main__":
    unittest.main(verbosity=2)
