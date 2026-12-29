"""Choose visibly identical ordinary conversation titles, using only a synthetic loopback service."""
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_thread_finder_webkit import ThreadFinderWebKit
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class VisibleThreadIdentity(ThreadFinderWebKit):
    def test_collapsed_spacing_distinguishes_exact_conversation_before_opening(self):
        _, _, current = self.seed()
        with patch('assistant_store.utc', return_value='2026-01-01T12:10:10.000000+00:00'):
            first = self.create('Budget Q4', 'first synthetic conversation')
            second = self.create('Budget  Q4', 'second synthetic conversation')
        self.poll()
        calls = []
        original = Handler.reply

        def observe(handler, status, body, html=False):
            if handler.server is self.srv and 'WebKit' in handler.headers.get('User-Agent', ''):
                calls.append((handler.command, handler.path))
            return original(handler, status, body, html)

        with patch.object(Handler, 'reply', observe):
            self.focus_query()
            self.type_query('budget')
            self.visible_ids([second, first])
            self.b.expect("[...document.querySelectorAll('#threads button')].every(b=>b.innerText==='Budget Q4')"
                          "&&new Set([...document.querySelectorAll('#threads button')].map(b=>b.textContent)).size===2",
                          "fixture titles must render identically while retaining distinct literal names")
            self.b.expect("[...document.querySelectorAll('#threads button')].every(b=>"
                          "b.nextElementSibling.id===b.getAttribute('aria-describedby')&&"
                          "b.nextElementSibling.innerText.includes('编号 '+b.dataset.threadId.slice(0,8)))&&"
                          "new Set([...document.querySelectorAll('#threads button')].map(b=>b.nextElementSibling.innerText)).size===2",
                          "identical visible and spoken rows lack distinct, readable target identifiers")
            keypress(self.b, 0xff54)
            keypress(self.b, 0xff54)
            self.b.expect(f"document.activeElement.dataset.threadId==='{first}'&&active==='{current}'&&"
                          "document.querySelector('#prompt').value==='仅保留在当前会话的草稿'", "finder changed draft or selected target")
            self.assertEqual(calls, [], "disambiguation must use only the already loaded catalogue")
            keypress(self.b, 0xff0d)
            self.b.expect(f"active==='{first}'&&document.querySelector('#messages .human p')?.textContent==='first synthetic conversation'",
                          "explicit Enter did not open the indicated row")
            self.assertEqual([path for method, path in calls if method=='GET' and path in
                              {BASE+'/threads/'+t for t in (first, second, current)}], [BASE+'/threads/'+first])
            self.assertFalse(any(method=='POST' for method, _ in calls))
            self.assertEqual(self.turns, [])


if __name__ == '__main__':
    private_display()
    case = 'test_collapsed_spacing_distinguishes_exact_conversation_before_opening'
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite([VisibleThreadIdentity(case)])).wasSuccessful())
