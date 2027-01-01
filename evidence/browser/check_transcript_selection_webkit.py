"""Bound native Select All to the focused desktop conversation, not other panels."""
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_live_conversation_webkit import LiveConversation
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class TranscriptSelection(TestCase):
    setUp = LiveConversation.setUp
    setup_chats = LiveConversation.setup_chats
    poll = LiveConversation.poll

    def test_jump_to_arrival_then_select_all_stays_in_current_transcript(self):
        a, sibling = self.setup_chats()
        path = BASE + "/threads/" + a
        self.api.request(path, {"text": "已保存的旧段落。\n" * 75})
        self.poll()
        b = self.b
        b.act("window.box=$('messages');window.ed=$('prompt');ed.value='不属于记录的私人草稿';"
              "ed.dispatchEvent(new Event('input'));ed.setSelectionRange(1,4,'backward');"
              "box.focus();box.scrollTop=0")
        self.api.request(path, {"text": "刚收到的新问题"})
        self.poll()
        b.expect("!$('jumpIncoming').hidden", "arrival is not available in scrollback")
        b.act("$('jumpIncoming').focus()")
        keypress(b, 0xff0d)
        b.expect("document.activeElement?.matches('#messages > .bubble')&&"
                 "document.activeElement.querySelector('p')?.textContent==='刚收到的新问题'",
                 "jump did not focus the actual arrival")
        keypress(b, ord('a'), modifier=0xffe3)
        b.expect("getSelection().rangeCount===1&&"
                 "box.contains(getSelection().getRangeAt(0).commonAncestorContainer)&&"
                 "getSelection().getRangeAt(0).cloneContents().textContent===box.textContent",
                 "Select All after jumping to an arrival included unrelated dashboard text")
        b.expect("!getSelection().toString().includes(ed.value)&&"
                 "!getSelection().toString().includes('已在本机保存 B')&&"
                 "document.activeElement.matches('#messages > .bubble')&&"
                 "ed.selectionStart===1&&ed.selectionEnd===4&&ed.selectionDirection==='backward'",
                 "selection escaped the chat or disturbed the editor")
        self.assertEqual(self.turns, [])

    def test_select_all_scoped_to_one_history_during_incoming_turn(self):
        a, sibling = self.setup_chats()
        b = self.b
        b.act("window.box=$('messages');window.ed=$('prompt');window.draft='绝不带出的草稿';"
              "ed.value=draft;ed.dispatchEvent(new Event('input'));ed.setSelectionRange(1,4,'backward');"
              "box.focus();window.pick=()=>getSelection().getRangeAt(0);")
        b.expect("document.activeElement===box&&box.querySelector('.human p')", "native history focus")
        posts = []
        original = Handler.reply

        def observe(h, status, body, html=False):
            if h.server is self.srv and h.command == 'POST' and 'WebKit' in h.headers.get('User-Agent',''):
                posts.append(h.path)
            return original(h, status, body, html)

        with patch.object(Handler, 'reply', observe):
            keypress(b, ord('a'), modifier=0xffe3)
            b.expect("getSelection().rangeCount===1&&box.contains(pick().commonAncestorContainer)&&"
                     "pick().cloneContents().textContent===box.textContent",
                     "Select All included other dashboard panels or omitted part of this conversation")
            b.act("window.originalExcerpt=getSelection().toString()")
            b.expect("originalExcerpt.includes('已在本机保存 A')&&document.activeElement===box&&ed.value===draft&&"
                     "ed.selectionStart===1&&ed.selectionEnd===4&&ed.selectionDirection==='backward'",
                     "selection lost the useful text, editor selection or focus")
            self.api.request(BASE+"/threads/"+a, {"text":"后来才出现的文字"})
            self.poll()
            b.expect("box.lastElementChild&&box.textContent.includes('后来才出现的文字')&&"
                     "getSelection().toString()===originalExcerpt&&document.activeElement===box",
                     "an incoming turn silently changed what the reader would copy")
            # Same-titled sibling: the next deliberate selection must use its own rows.
            b.act(f"document.querySelector('#threads [data-thread-id=\"{sibling}\"]').click()")
            b.expect("document.querySelector('#messages .human p')?.textContent==='已在本机保存 B'", "sibling history shown")
            b.act("box.focus()")
            keypress(b, ord('a'), modifier=0xffe3)
            b.expect("box.contains(pick().commonAncestorContainer)&&getSelection().toString().includes('已在本机保存 B')&&"
                     "!getSelection().toString().includes('已在本机保存 A')","copied another thread's history")
            b.act("ed.value='另一个未发送的草稿';ed.focus();ed.setSelectionRange(1,3)")
            keypress(b, ord('a'), modifier=0xffe3)
            b.expect("ed.selectionStart===0&&ed.selectionEnd===ed.value.length&&document.activeElement===ed",
                     "native editor Select All was intercepted")
        self.assertEqual(posts, [])


if __name__ == '__main__':
    private_display()
    main(defaultTest='TranscriptSelection', verbosity=2)
