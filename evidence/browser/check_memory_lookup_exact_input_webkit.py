"""A real paste must not silently ask for a different saved preference."""
from ctypes import CDLL, c_char_p, c_void_p, c_int
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fx
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import bind


class MemoryLookupExactInput(unittest.TestCase):
    setUp = fx.OrdinaryMemoryFilter.setUp
    open = fx.OrdinaryMemoryFilter.open
    poll = fx.OrdinaryMemoryFilter.poll

    def check_input(self, exact, invalid):
        seed = self.api.request(fx.ROUTE, {"text": "记忆[" + exact + "]：只用于已确认的标签"})
        self.poll(); self.open()
        b = self.b
        b.act("window.f=$('memLookupLabel');window.pastes=0;f.addEventListener('paste',()=>pastes++);"
              "$('memText').value='新增草稿保留';$('prompt').value='聊天草稿保留'")
        gtk, gdk = CDLL('libgtk-3.so.0'), CDLL('libgdk-3.so.0')
        width = 320 if len(exact) == 48 else 1160
        window = bind(gtk, 'gtk_widget_get_toplevel', c_void_p, c_void_p)(b.view)
        bind(gtk, 'gtk_window_resize', None, c_void_p, c_int, c_int)(window, width, 680)
        b.expect(f"innerWidth==={width} && document.documentElement.scrollWidth===innerWidth && "
                 "f.getBoundingClientRect().right<=$('memLookupRun').getBoundingClientRect().left",
                 "lookup field obscures the action or overflows")
        atom = bind(gdk, 'gdk_atom_intern_static_string', c_void_p, c_char_p)(b'CLIPBOARD')
        clip = bind(gtk, 'gtk_clipboard_get', c_void_p, c_void_p)(atom)
        put = bind(gtk, 'gtk_clipboard_set_text', None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL('libwebkit2gtk-4.1.so.0'), 'webkit_web_view_execute_editing_command',
                     None, c_void_p, c_char_p)
        def paste_label(text, count):
            b.act("f.focus();f.select()")
            put(clip, text.encode(), -1); paste(b.view, b'Paste')
            b.expect(f"pastes==={count}", "GTK paste did not reach the actual label field")
        wire = []
        original = AssistantAPI.handle
        def observe(service, method, path, payload=None):
            if service is self.srv.assistant:
                wire.append((method, path, payload))
            return original(service, method, path, payload)
        with patch.object(AssistantAPI, 'handle', observe):
            paste_label(exact, 1); keypress(b, 0xff0d)
            b.expect("$('memLookupValue').textContent==='只用于已确认的标签'", "exact lookup did not finish")
            self.assertEqual(wire, [('POST', fx.ROUTE, {'lookup': exact})]); wire.clear()
            paste_label(invalid, 2); b.act("$('memLookupRun').click()")
            b.expect("$('memLookupStatus').textContent && !$('memLookupRun').disabled", "lookup did not settle")
            self.assertEqual(wire, [], "invalid paste queried a different preference")
            b.expect("f.value===" + json.dumps(invalid) + " && document.activeElement===f && "
                     "f.getAttribute('aria-invalid')==='true' && $('memLookupValue').hidden && "
                     "f.getAttribute('aria-describedby').split(' ').some(id=>$(id)?.textContent.includes('未查询'))",
                     "invalid label or its correction guidance lost")
            paste_label(exact, 3)
            b.expect("!f.hasAttribute('aria-invalid') && $('memLookupValue').hidden", "stale error or value")
            # WebKit may expose the IME confirm key as Enter before compositionend.
            b.act("f.dispatchEvent(new CompositionEvent('compositionstart'));"
                  "f.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true}));"
                  "f.dispatchEvent(new CompositionEvent('compositionend'));")
            self.assertEqual(wire, [], "IME confirmation became a lookup")
            keypress(b, 0xff0d)
            b.expect("$('memLookupValue').textContent==='只用于已确认的标签'", "corrected exact lookup failed")
            b.expect("$('memText').value==='新增草稿保留' && $('prompt').value==='聊天草稿保留'", "draft lost")
            self.assertEqual(wire, [('POST', fx.ROUTE, {'lookup': exact})])
        self.assertEqual(self.api.request(BASE)['memory'], [seed])

    def test_multiline_paste_not_collapsed_to_another_preference(self):
        self.check_input('周报 语言', '周报\n语言')

    def test_long_paste_not_truncated_to_existing_48_scalar_tag(self):
        self.check_input('𠮷' * 48, '𠮷' * 48 + '乙')


if __name__ == '__main__':
    unittest.main(verbosity=2)
