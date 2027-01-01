"""Return to a desktop conversation by its displayed handoff tail. Synthetic WebKit only."""
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from evidence.browser.check_thread_finder_webkit import ThreadFinderWebKit
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class HandoffTail(ThreadFinderWebKit):
    def test_displayed_tail_finds_every_matching_thread_without_opening(self):
        a, b, current = self.seed()
        tail = current[-8:]
        self.b.act("$('phoneHandoff').open=true")
        self.b.expect(f"$('phoneHandoffTail').innerText==='{tail}'", "real handoff tail not displayed")
        # Deliberate prefix / suffix collision in the installed SQLite catalogue.
        other = tail + '0' * 24
        with patch('assistant_store.new_id', return_value=other):
            self.assertEqual(self.create('正在编辑的会话'), other)
        self.poll()
        traffic = []
        original = Handler.reply

        def count(handler, status, body, html=False):
            if handler.server is self.srv and 'WebKit' in handler.headers.get('User-Agent', ''):
                traffic.append((handler.command, handler.path))
            return original(handler, status, body, html)

        with patch.object(Handler, 'reply', count):
            self.focus_query()
            self.b.act("{const f=$('threadFilter'); f.value=$('phoneHandoffTail').innerText.toUpperCase();"
                       "f.dispatchEvent(new Event('input',{bubbles:true}))}")
            self.visible_ids([other, current])
            self.b.expect(f"document.querySelector('[data-thread-id=\"{current}\"]').nextElementSibling.innerText"
                          f".includes('尾号 {tail}')", "matching tail not identified on its own row")
            keypress(self.b, 0xff0d)
            self.b.expect(f"active==='{current}'&&document.activeElement.id==='threadFilter'&&"
                          "$('prompt').value==='仅保留在当前会话的草稿'&&$('title').value==='另一个未提交的会话标题'",
                          "ambiguous tail auto-opened a chat or changed unsent drafts")
            self.b.act("{const f=$('threadFilter'); f.value=f.value.slice(1);"
                       "f.dispatchEvent(new Event('input',{bubbles:true}))}")
            self.visible_ids([])
            self.assertEqual(traffic, [], 'local return lookup sent a request')
        self.no_writes(a, b, current)


if __name__ == '__main__':
    private_display()
    suite = TestSuite([HandoffTail('test_displayed_tail_finds_every_matching_thread_without_opening')])
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
