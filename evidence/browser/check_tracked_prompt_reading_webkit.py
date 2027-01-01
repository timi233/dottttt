"""Read the exact local message before deciding whether to retry a saved turn."""
import json
from uuid import uuid4
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_live_conversation_webkit import LiveConversation
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class TrackedPromptReading(TestCase):
    setUp = LiveConversation.setUp
    setup_chats = LiveConversation.setup_chats
    poll = LiveConversation.poll

    def test_review_long_shared_prefix_before_retry_without_any_write(self):
        thread, sibling = self.setup_chats()
        store = self.srv.assistant.store
        prefix = "原" * 179 + "𠮷" + "附注" * 10
        first = prefix + "\n只核对甲，不做其他操作。"
        second = prefix + "\n只核对乙，不做其他操作。"
        store.begin_turn(thread, str(uuid4()), first)
        op = str(uuid4())
        store.begin_turn(thread, op, second)
        b = self.b
        self.poll()
        b.expect("$('turnList').children.length===2", "two ordinary local tracked turns not loaded")
        posts = []
        original = Handler.reply

        def observe(h, status, body, html=False):
            if h.server is self.srv and h.command == 'POST' and 'WebKit' in h.headers.get('User-Agent',''):
                posts.append(h.path)
            return original(h, status, body, html)

        with patch.object(Handler, 'reply', observe):
            b.act("window.ed=$('prompt');ed.value='自己正在写的草稿';ed.dispatchEvent(new Event('input'));"
                  "ed.setSelectionRange(2,5,'backward')")
            b.expect("$('turnList').children[0].querySelector('details summary')&&"
                     "$('turnList').children[0].querySelector('details').open===false",
                     "long retry prompt has no keyboard-accessible full-original review")
            b.act("window.card=$('turnList').children[0];window.toggle=card.querySelector('summary');toggle.focus()")
            keypress(b, 0xff0d)
            b.expect("card.querySelector('details').open&&card.querySelector('details p').innerText==="
                     +json.dumps(second)+"&&!card.innerText.includes('核对甲')&&!card.innerText.includes('�')",
                     "wrong or UTF-16-split message; distinguishing last line was lost")
            store.begin_turn(thread,str(uuid4()),"新来的短消息")
            self.poll()
            b.expect("$('turnList').children.length===3&&$('turnList').children[1]===card&&"
                     "card.querySelector('details').open&&document.activeElement===toggle&&"
                     "!$('turnList').children[0].querySelector('details')&&"
                     "ed.value==='自己正在写的草稿'&&ed.selectionDirection==='backward'&&ed.selectionStart===2&&ed.selectionEnd===5",
                     "new pending turn took focus, hid original, or mutated the draft")
            b.act(f"document.querySelector('#threads [data-thread-id=\"{sibling}\"]').click()")
            b.expect(f"active==='{sibling}'&&$('turnTray').hidden&&!$('turnList').children.length", "stale retry cards in sibling")
        self.assertEqual(posts, [])
        self.assertEqual(store.turn_status(thread,op)["attempts"],0)
        self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    main(defaultTest='TrackedPromptReading',verbosity=2)
