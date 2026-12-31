"""A real paste of a long identifying suffix must not search a shorter prefix."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ExactWorkbenchSearch(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_long_pasted_query_keeps_suffix_and_never_selects_or_submits(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        api = LocalAPI(self.srv.server_port)
        prefix = "现场核验𠮷" * 30
        first = api.create(prefix+"甲区", 2)["batch_id"]
        title = prefix+"乙区"
        other = api.create(title, 2)["batch_id"]
        long_title = "𠮷" * 8191+"终"
        exact_limit = api.create(long_title, 2)["batch_id"]
        baseline = api.tasks()
        # Hold the ordinary passive timer so the user interaction's HTTP count is
        # exact. Do not replace fetch, the search handler, task rows or service.
        reply = Handler.reply
        def clock(h, status, body, html=False):
            if h.server is self.srv and h.path == "/" and html and h.command == "GET":
                native_clock = (b"const nativeTimer=window.setInterval;window.setInterval=(f,ms,...a)=>{"
                                b"if(ms===2500){window.pollWorkbench=()=>f(...a);return 0}"
                                b"return nativeTimer(f,ms,...a)};")
                body = body.replace(b"'use strict';",b"'use strict';"+native_clock,1)
            return reply(h,status,body,html)
        with patch.object(Handler,"reply",clock):
            self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/")
            self.b.expect("typeof pollWorkbench==='function' && items.length===3 && !busy", "three tasks not ready")
        self.b.act("el('new').click();el('prompt').value='保留🪷原草稿';el('prompt').dispatchEvent(new Event('input'));"
                   "el('prompt').setSelectionRange(1,4,'backward');"
                   f"document.querySelector('#list [data-task-id=\"{first}\"] button').click();"
                   "window.q=el('taskFind');window.count=0;q.addEventListener('input',()=>++count);"
                   "window.ids=()=>[...el('list').querySelectorAll('[data-task-id]')].map(x=>x.dataset.taskId)")
        self.b.expect(f"selected==='{first}' && !el('detail').hidden", "initial selection missing")
        gtk,gdk=CDLL("libgtk-3.so.0"),CDLL("libgdk-3.so.0")
        atom=bind(gdk,"gdk_atom_intern_static_string",c_void_p,c_char_p)(b"CLIPBOARD")
        clip=bind(gtk,"gtk_clipboard_get",c_void_p,c_void_p)(atom)
        put=bind(gtk,"gtk_clipboard_set_text",None,c_void_p,c_char_p,c_int)
        edit=bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_web_view_execute_editing_command",None,c_void_p,c_char_p)
        def paste(value,n):
            self.b.act("q.focus();q.select()")
            self.b.expect("document.activeElement===q", "search not focused")
            put(clip,value.encode(),-1);edit(self.b.view,b"Paste")
            self.b.expect(f"count==={n}", "native paste not received")
        retained=(f"selected==='{first}' && location.hash==='#task={first}' && "
                  "el('prompt').value==='保留🪷原草稿' && el('prompt').selectionStart===1 && "
                  "el('prompt').selectionEnd===4 && el('prompt').selectionDirection==='backward' && document.activeElement===q")
        with self.observe() as requests:
            paste(title,1)
            self.b.expect(f"q.value==={json.dumps(title)} && ids().join()==='{other}' && "+retained,
                          "native search paste dropped the distinguishing suffix or changed the open task")
            paste(long_title,2)
            self.b.expect(f"Array.from(q.value).length===8192 && q.value.endsWith('终') && ids().join()==='{exact_limit}' && "+retained,
                          "longest valid task instruction not searchable as pasted")
            paste(long_title+"错",3)
            self.b.expect("Array.from(q.value).length===8193 && q.value.endsWith('终错') && !ids().length && "
                          "q.getAttribute('aria-invalid')==='true' && el('taskFindStatus').textContent.includes('8192') && "+retained,
                          "overlength search silently reused a prefix instead of keeping the text for correction")
            self.b.act("el('taskFindClear').click()")
            self.b.expect("q.value==='' && !q.hasAttribute('aria-invalid') && ids().length===3 && "+retained,
                          "clear did not restore all loaded rows, focus and original task")
            self.assertEqual(requests,[])
        self.assertEqual(api.tasks(),baseline)
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="ExactWorkbenchSearch", verbosity=2)
