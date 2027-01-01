"""The receipt for a manually created chat must not redirect another editor's next key."""
from threading import Event
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from server import Handler


class ManualCreateFocus(TestCase):
    setUp = Fixture.setUp
    held = Fixture.held

    def prove(self, other):
        b, api, store = self.b, self.api, self.srv.assistant.store
        old = api.request(BASE + "/threads", {"title": "Original"})["id"]
        b.act("window.testPoll()")
        b.expect(f"!!document.querySelector('[data-thread-id=\"{old}\"]')", "original conversation missing")
        b.act(f"document.querySelector('[data-thread-id=\"{old}\"]').click()")
        b.expect(f"active==='{old}' && document.activeElement===$('prompt')", "original not open")
        b.act("$('prompt').value='my old draft';$('prompt').setSelectionRange(3,6,'backward');"
              "$('title').focus();document.execCommand('insertText',false,'Next')")
        posts, entered, release = [], Event(), Event()
        reply = Handler.reply

        def gate(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST":
                posts.append(handler.path)
                if handler.path == BASE + "/threads":
                    entered.set()
                    if not release.wait(20):
                        raise AssertionError("manual creation receipt not released")
            return reply(handler, status, body, html)

        with patch.object(Handler, "reply", gate):
            try:
                keypress(b, 0xff0d)  # Submit the focused title as an ordinary user.
                self.held(entered)
                if other:
                    b.act("$('memPanel').open=true;$('memText').focus();"
                          "document.execCommand('insertText',false,'left right');"
                          "$('memText').setSelectionRange(5,10,'backward')")
                    b.expect("document.activeElement===$('memText') && threadBusy", "unrelated editor not active")
                release.set()
                b.expect(f"active && active!=='{old}' && !threadBusy && $('chatTitle').textContent==='Next'",
                         "explicit manual creation had no receipt")
                keypress(b, ord("x"))
                if other:
                    b.expect("document.activeElement===$('memText') && $('memText').value==='left x' && $('prompt').value===''",
                             "late receipt redirected a keystroke into the other conversation")
                else:
                    b.expect("document.activeElement===$('prompt') && $('prompt').value==='x'",
                             "ordinary manual creation no longer enters the new conversation")
            finally:
                release.set()
            b.act(f"document.querySelector('[data-thread-id=\"{old}\"]').click()")
            b.expect("$('prompt').value==='my old draft' && $('prompt').selectionStart===3 && "
                     "$('prompt').selectionEnd===6 && $('prompt').selectionDirection==='backward'",
                     "previous conversation's private draft or range changed")
        self.assertEqual(posts, [BASE + "/threads"], "changing editor caused an extra write")
        rows = store.threads()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(store.history(row["id"]), [])

    def test_receipt_leaves_later_editor_and_its_replacement_range_in_place(self):
        self.prove(True)

    def test_no_intervening_edit_still_enters_the_new_chat(self):
        self.prove(False)


if __name__ == "__main__":
    private_display()
    main(defaultTest="ManualCreateFocus", verbosity=2)
