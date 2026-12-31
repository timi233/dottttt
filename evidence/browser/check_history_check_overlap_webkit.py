"""A requested history check shares a passive read and still reports its outcome."""
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_live_conversation_webkit import LiveConversation
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class OverlappingCheck(TestCase):
    setUp = LiveConversation.setUp
    setup_chats = LiveConversation.setup_chats
    held = LiveConversation.held

    def test_button_joins_active_head_read_and_reports_the_result(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        a, other = self.setup_chats()
        path = BASE + "/threads/" + a
        b = self.b
        b.act("window.ed=$('prompt');ed.value='本页草稿';ed.dispatchEvent(new Event('input'));"
              "ed.setSelectionRange(2,2);window.original=$('messages').firstElementChild")
        real = Handler.reply
        # Normal/no change, transient failure, late completion after selecting a sibling.
        for mode in ("unchanged", "unavailable", "switched"):
            with self.subTest(mode=mode):
                got, release = Event(), Event()
                heads, transcript_reads, writes = [], [], []
                def delay(h, status, body, html=False):
                    if h.server is self.srv and "WebKit" in h.headers.get("User-Agent", ""):
                        if h.command == "POST":
                            writes.append(h.path)
                        elif h.path == path:
                            transcript_reads.append(h.path)
                        elif h.path == path + "/history-head":
                            heads.append(h.path)
                            got.set()
                            if not release.wait(15):
                                raise AssertionError("synthetic head not released")
                            if mode == "unavailable":
                                status, body = 503, {"error": "fixture offline"}
                    return real(h, status, body, html)
                with patch.object(Handler, "reply", delay):
                    try:
                        b.act("window.settled=false;window.testPoll().then(()=>window.settled=true)")
                        self.held(got)
                        b.act("$('checkHistory').focus()")
                        keypress(b, 0xff0d)
                        b.expect("$('historySyncStatus').textContent==='正在核对新消息。'",
                                 "explicit button did not join the pending read")
                        if mode == "switched":
                            b.act(f"document.querySelector('#threads [data-thread-id=\"{other}\"]').click()")
                            b.expect("$('messages').querySelector('.human p')?.textContent==='已在本机保存 B'",
                                     "same-name sibling did not open")
                        release.set()
                        b.expect("window.settled", "background check did not finish")
                        if mode == "switched":
                            b.expect("$('historySyncStatus').textContent===''", "old result crossed threads")
                        else:
                            expected = ("没有新消息。" if mode == "unchanged" else "暂时无法读取新消息，保留原记录。")
                            b.expect(f"$('historySyncStatus').textContent==='{expected}'",
                                     "finished read did not announce: " + expected)
                            b.expect("document.activeElement.id==='checkHistory'&&original.isConnected&&"
                                     "ed.value==='本页草稿'&&ed.selectionStart===2",
                                     "manual check lost draft/focus or repainted history")
                    finally:
                        release.set()
                self.assertEqual(heads, [path + "/history-head"])
                self.assertEqual(transcript_reads, [])
                self.assertEqual(writes, [])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="OverlappingCheck", verbosity=2)
