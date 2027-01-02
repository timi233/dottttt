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

    def test_pasted_zero_width_breaks_do_not_hide_identical_row_identities(self):
        _, _, current = self.seed()
        titles = ('Budget Q4', 'Budget Q\u200b4', 'Budget Q\u20604', 'Budget Q3')
        with patch('assistant_store.utc', return_value='2026-01-01T12:10:10.000000+00:00'):
            ids = [self.create(title, 'record '+str(i)) for i, title in enumerate(titles)]
        self.poll()
        original = Handler.reply
        calls = []
        def observe(handler, status, body, html=False):
            if handler.server is self.srv and 'WebKit' in handler.headers.get('User-Agent', ''):
                calls.append((handler.command, handler.path))
            return original(handler, status, body, html)

        with patch.object(Handler, 'reply', observe):
            self.focus_query()
            self.type_query('budget')
            self.visible_ids(list(reversed(ids)))
            self.b.act("window.budgetRow=id=>document.querySelector('#threads button[data-thread-id=\"'+id+'\"]');"
                       "window.suffixX=b=>{const n=b.firstChild,r=document.createRange();"
                       "r.setStart(n,n.length-1);r.setEnd(n,n.length);"
                       "return r.getBoundingClientRect().left-b.getBoundingClientRect().left}")
            self.b.expect(f"Math.abs(suffixX(budgetRow('{ids[0]}'))-suffixX(budgetRow('{ids[1]}')))<1&&"
                          f"Math.abs(suffixX(budgetRow('{ids[0]}'))-suffixX(budgetRow('{ids[2]}')))<1",
                          'pasted separators must have no visible advance in these titles')
            for tid, literal in zip(ids[:3], titles):
                self.b.expect(f"budgetRow('{tid}').textContent==='{literal}'&&"
                              f"document.getElementById(budgetRow('{tid}').getAttribute('aria-describedby'))"
                              f".innerText.includes('编号 {tid[:8]}')",
                              'same-looking pasted title lacks its own readable identifier')
            self.b.expect(f"!budgetRow('{ids[3]}').nextElementSibling.innerText.includes('编号')&&"
                          f"active==='{current}'&&$('prompt').value==='仅保留在当前会话的草稿'",
                          'unrelated title or current draft changed')
            self.assertEqual(calls, [])
            for _ in range(3):
                keypress(self.b, 0xff54)
            keypress(self.b, 0xff0d)
            self.b.expect(f"active==='{ids[1]}'&&$('chatTitle').textContent==='{titles[1]}'&&"
                          "document.querySelector('#messages .human p')?.textContent==='record 1'",
                          'explicit activation must keep the literal title and open only that row')
            self.assertEqual([path for method, path in calls if method=='GET' and path in
                              {BASE+'/threads/'+t for t in [*ids,current]}], [BASE+'/threads/'+ids[1]])
            self.assertFalse(any(method=='POST' for method, _ in calls))
            self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    cases = [n for n in VisibleThreadIdentity.__dict__ if n.startswith('test_')]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(VisibleThreadIdentity(n) for n in cases)).wasSuccessful())
