"""Find the first newly appended, already-rendered message without re-reading history."""
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_live_conversation_webkit import LiveConversation
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class ArrivalJump(TestCase):
    setUp = LiveConversation.setUp
    setup_chats = LiveConversation.setup_chats
    poll = LiveConversation.poll

    def test_explicit_jump_to_first_arrival_across_polls_and_retire_on_switch(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a, sibling = self.setup_chats()
        path = BASE + "/threads/" + a
        self.api.request(path, {"text": "旧消息的细节。\n" * 85})
        self.poll()
        b = self.b
        b.act("window.box=$('messages');window.ed=$('prompt');ed.value='尚未发送';"
              "ed.dispatchEvent(new Event('input'));ed.setSelectionRange(2,2);"
              "box.focus();box.scrollTop=2;window.before=box.scrollTop")
        b.expect("box.scrollHeight>4*box.clientHeight&&document.activeElement===box", "long reading fixture")
        self.api.request(path, {"text": "新增起点 A。\n" * 48})
        self.poll()
        self.api.request(path, {"text": "后续一批 B。\n" * 48})
        self.poll()
        b.expect("document.activeElement===box&&Math.abs(box.scrollTop-before)<=1&&"
                 "[...box.querySelectorAll('p')].some(p=>p.textContent.startsWith('后续一批'))",
                 "passive arrivals moved reader or were not appended")
        b.expect("!!document.querySelector('#jumpIncoming:not([hidden])')",
                 "missing in-page way to locate first incoming message from scrollback")
        requests = []
        orig = Handler.reply
        def observe(h, status, body, html=False):
            if h.server is self.srv and "WebKit" in h.headers.get("User-Agent", ""):
                requests.append((h.command, h.path))
            return orig(h, status, body, html)
        with patch.object(Handler, "reply", observe):
            b.act("$('jumpIncoming').focus()")
            keypress(b, 0xff0d)
            b.expect("document.activeElement?.querySelector('p')?.textContent.startsWith('新增起点 A')&&"
                     "Math.abs(document.activeElement.getBoundingClientRect().top-box.getBoundingClientRect().top)<20&&"
                     "box.scrollHeight-box.clientHeight-box.scrollTop>box.clientHeight&&$('jumpIncoming').hidden&&"
                     "ed.value==='尚未发送'&&ed.selectionStart===2", "jump missed earliest arrival or changed draft")
            b.spin(.12)
        self.assertEqual(requests, [])
        self.api.request(path, {"text":"又一批新增"})
        self.poll()
        b.expect("!$('jumpIncoming').hidden", "next arrivals should be reachable")
        b.act(f"document.querySelector('#threads [data-thread-id=\"{sibling}\"]').click()")
        b.expect("$('jumpIncoming').hidden&&box.querySelector('p')?.textContent==='已在本机保存 B'",
                 "other conversation inherited jump")
        self.assertEqual(self.turns, [])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="ArrivalJump", verbosity=2)
