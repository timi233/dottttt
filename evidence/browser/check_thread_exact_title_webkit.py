"""A pasted conversation name must keep its distinguishing suffix, in creation and lookup."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.check_thread_finder_webkit import ThreadFinderWebKit
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class ExactThreadTitle(ThreadFinderWebKit):
    def paste(self, field, value):
        b = self.b
        b.act(f"window.pasteSeen=false;const f=$('{field}');f.focus();f.select();"
              "f.addEventListener('paste',()=>window.pasteSeen=true,{once:true})")
        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(
            bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD"))
        bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)(clip, value.encode(), -1)
        bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
             None, c_void_p, c_char_p)(b.view, b"Paste")
        b.expect("pasteSeen", "private WebKit clipboard did not dispatch Paste")

    def observe(self, calls):
        original = AssistantAPI.handle
        def record(api, method, path, payload=None):
            if api is self.srv.assistant:
                calls.append((method, path, payload))
            return original(api, method, path, payload)
        return patch.object(AssistantAPI, 'handle', record)

    def test_manual_create_rejects_whole_161_then_stores_exact_160_once(self):
        _, _, prior = self.seed()
        exact = '𠮷' * 156 + '最终乙版'
        over = exact + '误'
        self.assertEqual((len(exact),len(over)), (160,161))
        calls = []
        with self.observe(calls):
            self.paste('title', over)
            keypress(self.b, 0xff0d)
            self.b.expect(f"document.activeElement===$('title')&&active==='{prior}'&&"
                          "$('title').value===" + json.dumps(over) + "&&"
                          "$('title').getAttribute('aria-invalid')==='true'&&"
                          "$('title').getAttribute('aria-describedby').split(' ').some("
                          "id=>$(id)?.innerText.includes('161')&&$(id).innerText.includes('未新建'))",
                          "overlong name created a truncated conversation or lost the correction")
            self.assertFalse([c for c in calls if c[0] == 'POST'])
            self.b.expect("$('prompt').value==='仅保留在当前会话的草稿'", "wrong chat draft changed")
            keypress(self.b, 0xff08)  # Only remove the final erroneous character.
            self.b.expect("$('title').value==="+json.dumps(exact)+"&&$('title').getAttribute('aria-invalid')!=='true'",
                          "one-key correction lost exact 160-character name")
            self.assertFalse([c for c in calls if c[0] == 'POST'])
            keypress(self.b, 0xff0d)
            self.b.expect("!threadBusy&&$('chatTitle').textContent==="+json.dumps(exact)+
                          "&&$('title').value===''&&document.activeElement===$('prompt')", "exact creation not acknowledged")
        self.assertEqual([c for c in calls if c[0]=='POST'], [('POST',BASE+'/threads',{'title':exact})])
        rows = self.srv.assistant.store.threads()
        self.assertEqual([r['title'] for r in rows[:1]], [exact])
        self.assertEqual(len(rows), 8)
        self.assertFalse(self.srv.assistant.store.history(rows[0]['id']))
        self.assertFalse(self.turns)

    def test_pasted_exact_title_only_matches_intended_sibling(self):
        _, _, prior = self.seed()
        prefix = '𠮷' * 159
        first = self.create(prefix+'甲', '甲记录')
        second = self.create(prefix+'乙', '乙记录')
        self.poll()
        calls = []
        with self.observe(calls):
            self.paste('threadFilter', prefix+'乙')
            self.visible_ids([second])
            self.b.expect("$('threadFilter').value==="+json.dumps(prefix+'乙')+
                          f"&&active==='{prior}'&&$('prompt').value==='仅保留在当前会话的草稿'", "lookup changed query or draft")
            keypress(self.b, 0xff0d)
            self.assertEqual(calls, [], "pasting a query or Enter in the finder accessed the service")
            keypress(self.b, 0xff54)
            keypress(self.b, 0xff0d)
            self.b.expect(f"active==='{second}'&&document.querySelector('#messages .human p')?.textContent==='乙记录'",
                          "explicit activation read the wrong sibling")
        self.assertEqual([p for method,p,_ in calls if method=='GET' and p in
                          {BASE+'/threads/'+t for t in (first,second,prior)}], [BASE+'/threads/'+second])
        self.assertFalse([c for c in calls if c[0]=='POST'])
        self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(ExactThreadTitle(n)
        for n in ExactThreadTitle.__dict__ if n.startswith('test_'))).wasSuccessful())
