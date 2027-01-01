"""Returning to a conversation should keep the reader's place, not a sibling's."""
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_live_conversation_webkit import LiveConversation
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ReaderReturn(TestCase):
    setUp = LiveConversation.setUp
    setup_chats = LiveConversation.setup_chats
    poll = LiveConversation.poll

    def choose(self, thread, text):
        b = self.b
        b.act(f"document.querySelector('#threads [data-thread-id=\"{thread}\"]').click()")
        b.expect(f"active==='{thread}'&&[...$('messages').querySelectorAll('.human p')]"
                 f".some(p=>p.textContent.startsWith('{text}'))",
                 "real row switch did not settle")

    def test_return_to_middle_of_message_after_same_name_switch_and_new_arrivals(self):
        a, sibling = self.setup_chats()
        path, other = BASE+"/threads/"+a, BASE+"/threads/"+sibling
        self.api.request(path, {"text": "读到这里。\n"*95})
        self.api.request(path, {"text": "原尾部 A"})
        self.api.request(other, {"text": "其他记录。\n"*75})
        self.poll()
        b = self.b
        b.act("window.box=$('messages');window.editor=$('prompt');"
              "window.passage=()=>[...box.querySelectorAll('.human')].find(m=>m.querySelector('p').textContent.startsWith('读到这里'));"
              "window.gap=()=>box.scrollHeight-box.clientHeight-box.scrollTop;"
              "window.rel=()=>passage().getBoundingClientRect().top-box.getBoundingClientRect().top;"
              "box.scrollTop+=rel()+200;window.saved=rel();editor.value='没有发送的草稿';"
              "editor.dispatchEvent(new Event('input'));editor.setSelectionRange(2,4)")
        b.expect("saved< -195&&saved> -205&&gap()>box.clientHeight*2",
                 "fixture must actually be reading inside a long message")
        gets, posts = [], []
        reply = Handler.reply
        def observe(h, status, body, html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent",""):
                if h.command=="POST": posts.append(h.path)
                if h.command=="GET" and h.path in (path,other): gets.append(h.path)
            return reply(h,status,body,html)
        with patch.object(Handler,"reply",observe):
            self.choose(sibling, "其他记录")
            b.expect("gap()<=1", "first visit inherited the other conversation's position")
            self.api.request(path, {"text": "离开后到达 A"})
            self.choose(a, "离开后到达")
            b.expect("Math.abs(rel()-saved)<=2&&gap()>box.clientHeight&&"
                     "editor.value==='没有发送的草稿'&&editor.selectionStart===2&&editor.selectionEnd===4&&document.activeElement===editor",
                     "return jumped away from the exact excerpt or disturbed current draft/focus")
            b.expect("!$('jumpIncoming').hidden","arrivals not reachable from parked place")
            b.act("$('jumpIncoming').click()")
            b.expect("$('jumpIncoming').hidden&&document.activeElement.querySelector('p')?.textContent==='离开后到达 A'",
                     "explicit local jump missed first arrival")
            self.choose(sibling, "其他记录")
            b.expect("gap()<=1", "returning tail follower lost its own position")
            b.spin(.1)
        self.assertEqual(gets,[other,path,other])
        self.assertEqual(posts,[])


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="ReaderReturn", verbosity=2)
