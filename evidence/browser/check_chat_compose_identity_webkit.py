"""Same-title target at the ordinary composer; synthetic loopback, no send or model."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_thread_finder_webkit import ThreadFinderWebKit
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ComposeIdentity(ThreadFinderWebKit):
    def test_compose_in_same_title_thread_with_filtered_or_distant_list(self):
        # Deliberately collide in the short display ID: enough information to choose
        # from the rail must also be available when the rail is out of view.
        a, b = ('a1cdef02' + c * 24 for c in '12')
        with patch('assistant_store.new_id', side_effect=[a, b]):
            self.assertEqual((self.create('回访周报'), self.create('回访周报')), (a, b))
        unique = self.create('预算核对')
        self.poll()
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        reads, writes = [], []
        original = Handler.reply
        def observe(handler, status, body, html=False):
            if handler.server is self.srv and 'WebKit' in handler.headers.get('User-Agent', ''):
                if handler.command == 'POST': writes.append(handler.path)
                if handler.command == 'GET' and handler.path in {BASE+'/threads/'+x for x in (a, b, unique)}:
                    reads.append(handler.path)
            return original(handler, status, body, html)
        def choose(t):
            self.b.act(f"document.querySelector('#threads button[data-thread-id=\"{t}\"]').focus()")
            self.b.expect(f"document.activeElement.dataset.threadId==='{t}'", "intended local row is not focused")
            keypress(self.b, 0xff0d)
            self.b.expect(f"active==='{t}'&&document.activeElement.id==='prompt'&&"
                          "document.querySelector('#messages [data-empty-history]')", "didn't open exact ordinary conversation")
        with patch.object(Handler, 'reply', observe):
            for width, thread in ((320, a), (1160, b)):
                resize(window, width, 700)
                self.b.expect(f'innerWidth==={width}', 'viewport did not settle')
                choose(thread)
                self.b.act("window.field=$('prompt');field.scrollIntoView({block:'center'});"
                           "window.hint=()=>document.querySelector('#sendForm #chatComposeIdentity');")
                self.b.expect(f"hint()&&!hint().hidden&&hint().innerText.includes('{thread}')&&"
                              "field.getAttribute('aria-describedby').split(' ').includes(hint().id)&&"
                              "hint().getBoundingClientRect().top>=0&&hint().getBoundingClientRect().bottom<=innerHeight&&"
                              "document.documentElement.scrollWidth<=innerWidth",
                              'same-title target is not identifiable at the focused message composer')
                keypress(self.b, ord('x'))
                self.b.expect("field.value==='x'", 'ordinary typing changed destination or lost focus')
                self.b.act("$('threadFilter').value='预算';$('threadFilter').dispatchEvent(new Event('input'));")
                self.b.expect(f"document.querySelectorAll('#threads button').length===1&&hint().innerText.includes('{thread}')"
                              "&&field.value==='x'&&document.activeElement===field",
                              'filter erased or changed the compose target')
                self.b.act("$('threadFilter').value='';$('threadFilter').dispatchEvent(new Event('input'));")
            choose(unique)
            self.b.expect("hint().hidden&&!hint().textContent&&field.value===''", 'different chat leaked previous identity/draft')
            self.assertEqual(reads, [BASE+'/threads/'+t for t in (a,b,unique)])
            self.assertFalse(writes)
            self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    case = 'test_compose_in_same_title_thread_with_filtered_or_distant_list'
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([ComposeIdentity(case)])).wasSuccessful())
