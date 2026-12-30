"""New memory must not commit a truncated prefix of the user's pasted note."""
from ctypes import CDLL, c_char_p, c_void_p, c_int
from unittest import TestCase, main
from unittest.mock import patch
import json

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_ordinary_memory_filter_webkit as fixture
from evidence.mobile.run_webkit_relay_draft import bind


class ExactMemoryPaste(TestCase):
    setUp = fixture.OrdinaryMemoryFilter.setUp
    open = fixture.OrdinaryMemoryFilter.open
    poll = fixture.OrdinaryMemoryFilter.poll

    def test_pasted_exception_is_never_stored_as_its_opposite(self):
        prior = self.api.request(fixture.ROUTE, {"text":"已保存的旧记忆"})
        self.poll(); self.open()
        b = self.b
        b.act("window.f=$('memText');window.save=$('memForm').querySelector('[type=submit]');"
              "$('prompt').value='不要发送的聊天草稿';window.pastes=0;"
              "f.addEventListener('paste',()=>pastes++);")
        gtk,gdk=CDLL('libgtk-3.so.0'),CDLL('libgdk-3.so.0')
        atom=bind(gdk,'gdk_atom_intern_static_string',c_void_p,c_char_p)(b'CLIPBOARD')
        clip=bind(gtk,'gtk_clipboard_get',c_void_p,c_void_p)(atom)
        put=bind(gtk,'gtk_clipboard_set_text',None,c_void_p,c_char_p,c_int)
        paste=bind(CDLL('libwebkit2gtk-4.1.so.0'),'webkit_web_view_execute_editing_command',
                   None,c_void_p,c_char_p)
        complete = '项目记忆：' + '本周只保留草稿。' * 120 + '甲' * 8 + '\n周五发送'
        complete += '。' * (1000-len(complete))
        # The full paste means the opposite of the first 1000 units.
        over = complete + '例外：未经确认不要发送。'
        exact = '合成备忘\n' + '甲' * 989 + '𠮷不发送。'
        self.assertEqual(len(complete), 1000)
        self.assertEqual(len(exact.encode('utf-16-le'))//2,1000)
        posts = []
        real = AssistantAPI.handle
        def track(service, method, path, payload=None):
            if service is self.srv.assistant and method=='POST':
                posts.append((path,payload))
            return real(service,method,path,payload)
        with patch.object(AssistantAPI,'handle',track):
            def put_note(value,i):
                b.act("f.focus();f.select()")
                put(clip,value.encode(),-1);paste(b.view,b'Paste')
                b.expect(f'pastes==={i}', 'real paste event was not delivered')
            put_note(over,1)
            b.act("save.click()")
            b.expect("f.value==="+json.dumps(over)+" && document.activeElement===f && "
                     "f.getAttribute('aria-invalid')==='true'",
                     "pasted exception lost or accepted as the clipped prefix")
            b.expect("f.getAttribute('aria-describedby').split(' ').some(id=>$(id)?.textContent.includes('未保存'))",
                     "invalid whole draft has no field-level feedback")
            self.assertEqual(posts,[])
            self.assertEqual(self.api.request(BASE)['memory'],[prior])
            put_note(exact,2)
            b.expect("f.value==="+json.dumps(exact)+" && f.getAttribute('aria-invalid')!=='true'",
                     "corrected exact paste or input feedback was lost")
            b.act("save.click()")
            b.expect("!memoryPointer && $('notice').textContent.includes('记忆已保存') && f.value===''",
                     "explicit corrected save did not finish")
            b.expect("$('prompt').value==='不要发送的聊天草稿'", "unrelated draft changed")
            self.assertEqual([(p,v.get('text')) for p,v in posts],[(fixture.ROUTE+'/once',exact)])
            self.assertEqual([x['text'] for x in self.api.request(BASE)['memory']],[exact,prior['text']])


if __name__=='__main__':
    main(verbosity=2)
