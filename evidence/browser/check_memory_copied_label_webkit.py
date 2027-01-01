"""An ordinary local tag lookup need not submit the value of a copied note."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class CopiedMemoryLabel(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    open = fx.OrdinaryMemoryFilter.open
    poll = fx.OrdinaryMemoryFilter.poll

    def test_recover_label_without_querying_pasted_note_or_guessing(self):
        tag = '来信称呼'
        copied = f'记忆[{tag}]：合成小张'
        neighbor = self.api.request(fx.ROUTE, {'text': '记忆[来信称呼2]：合成邻项'})
        note = self.api.request(fx.ROUTE, {'text': copied})
        self.poll(); self.open()
        b = self.b
        b.act("window.f=$('memLookupLabel');window.offer=()=>$('memLookupUseTag');"
              "window.pastes=0;f.addEventListener('paste',()=>pastes++);"
              "$('memText').value='另一条未保存的记忆';$('prompt').value='聊天草稿';"
              "$('prompt').setSelectionRange(1,3,'backward');f.focus()")
        gtk, gdk = CDLL('libgtk-3.so.0'), CDLL('libgdk-3.so.0')
        atom = bind(gdk, 'gdk_atom_intern_static_string', c_void_p, c_char_p)(b'CLIPBOARD')
        clip = bind(gtk, 'gtk_clipboard_get', c_void_p, c_void_p)(atom)
        put = bind(gtk, 'gtk_clipboard_set_text', None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL('libwebkit2gtk-4.1.so.0'), 'webkit_web_view_execute_editing_command',
                     None, c_void_p, c_char_p)
        wire, original = [], AssistantAPI.handle
        def observe(s, method, path, payload=None):
            if s is self.srv.assistant:
                wire.append((method, path, payload))
            return original(s, method, path, payload)
        def insert(raw, count):
            b.act('f.focus();f.select()')
            put(clip, raw.encode(), -1); paste(b.view, b'Paste')
            b.expect(f'pastes==={count} && f.value===' + json.dumps(raw), 'did not receive native paste')
        def lookup():
            keypress(b, 0xff0d)
            b.expect("$('memLookupStatus').textContent!=='' && !$('memLookupRun').disabled", 'lookup did not settle')
        with patch.object(AssistantAPI, 'handle', observe):
            insert(copied, 1); lookup()
            self.assertEqual(wire, [], 'pasted memory body was sent as if it were a lookup label')
            b.expect("offer()&&!offer().hidden && offer().innerText.includes('来信称呼') && "
                     "f.value===" + json.dumps(copied) + " && document.activeElement===f && "
                     "f.getAttribute('aria-invalid')==='true' && $('memLookupValue').hidden",
                     'cannot recover the visible tag without losing the original input')
            # Changing the text invalidates the old offer. A valid unrelated
            # field has not been queried, and even an old detached activation
            # cannot reuse the previous label.
            insert('来信称呼2', 2)
            b.act('offer().click()')
            b.expect("offer().hidden && f.value==='来信称呼2' && $('memLookupValue').hidden", 'stale offer reused')
            self.assertEqual(wire, [])
            # A second explicit paste may contain long prose. Only the tag is
            # the declared lookup argument, and only an exact explicit click sends it.
            insert(f'记忆[{tag}]:' + '合成正文' * 28, 3); lookup()
            self.assertEqual(wire, [])
            b.act('offer().focus()')
            keypress(b, 0xff0d)
            b.expect("$('memLookupValue').textContent==='合成小张' && f.value==='来信称呼' && "
                     "document.activeElement===f && offer().hidden && !f.hasAttribute('aria-invalid')",
                     'explicit lookup did not return only the chosen saved label')
            self.assertEqual(wire, [('POST', fx.ROUTE, {'lookup': tag})]); wire.clear()
            # Two pasted notes are never guessed or split.
            insert(copied + '\n记忆[另一个]：合成', 4); lookup()
            b.expect("offer().hidden && $('memLookupValue').hidden && f.getAttribute('aria-invalid')==='true'",
                     'offered one label from a multiline note')
            # A trailing newline or another note on the same line is not a
            # single unambiguous copied record. No value is sent on either path.
            for number, raw in ((5, copied + '\n'), (6, copied + '  ' + copied)):
                insert(raw, number); lookup()
                b.expect("offer().hidden && f.getAttribute('aria-invalid')==='true'", 'guessed a tag')
            b.expect("$('prompt').value==='聊天草稿' && $('prompt').selectionStart===1 && "
                     "$('prompt').selectionEnd===3 && $('prompt').selectionDirection==='backward' && "
                     "$('memText').value==='另一条未保存的记忆'", 'changed an unrelated draft')
            self.assertEqual(wire, [])
        self.assertEqual(self.api.request(BASE)['memory'], [note, neighbor])


if __name__ == '__main__':
    unittest.main(verbosity=2)
