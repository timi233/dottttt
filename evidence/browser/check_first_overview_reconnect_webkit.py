"""Failed first workspace read must not allow an unconfirmable conversation creation.

Actual stock WebKit, ordinary HTTP and temporary SQLite; only the first dashboard
responses are held/failed. Recovery is a read, not a replay of the create intent.
"""
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from server import Handler


class FirstOverviewReconnect(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def test_create_during_initial_outage_and_retry_after_repair(self):
        b, store = self.b, self.srv.assistant.store
        writes, reads = [], []
        previous = Handler.reply
        def observe(handler, code, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST":
                    writes.append((handler.path,code))
                elif handler.command == "GET" and handler.path == BASE:
                    reads.append(handler.path)
            return previous(handler, code, body, html)

        with patch.object(Handler, "reply", observe):
            self.drop.set()
            b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
            b.expect("!state.ready&&$('notice').textContent===initialReadUnavailable", "503 not observed")
            b.act("$('title').value='Synthetic new work';$('prompt').focus();"
                  "document.execCommand('insertText',false,'Synthetic unsent draft');"
                  "$('prompt').setSelectionRange(2,12,'backward');"
                  "$('newForm').requestSubmit();")
            b.expect("!threadBusy","create handled before checking first workspace")
            self.assertEqual(store.threads(), [], "startup create committed before its receipt could be verified")
            self.assertEqual(writes, [])
            b.expect("$('newForm').querySelector('button').disabled&&$('send').disabled&&"
                     "$('mode').textContent==='工作区未就绪'&&$('sendStatus').textContent.includes('尚未读取')&&"
                     "!$('firstOverviewRetry').hidden", "failed connection mistaken for pending/ready state")

            self.drop.clear()
            self.pause_list.set()
            b.act("$('firstOverviewRetry').focus();$('firstOverviewRetry').click();$('firstOverviewRetry').click()")
            self.held(self.list_held)
            self.assertEqual(len(reads), 2, "duplicate retry issued another read")
            self.release_list.set()  # this request still gets a 503
            b.expect("$('firstOverviewRetry').getAttribute('aria-disabled')==='false'&&"
                     "document.activeElement===$('firstOverviewRetry')&&!state.ready",
                     "retry did not return to a keyboard-operable state")
            keypress(b, 0xff0d)  # explicit keyboard retry after the still-failed read
            b.expect("state.ready&&$('firstOverviewRetry').hidden&&document.activeElement===$('prompt')&&"
                     "$('prompt').value==='Synthetic unsent draft'&&$('prompt').selectionStart===2&&"
                     "$('prompt').selectionEnd===12&&$('prompt').selectionDirection==='backward'&&"
                     "$('title').value==='Synthetic new work'&&!$('newForm').querySelector('button').disabled&&"
                     "!$('send').disabled", "successful read consumed or rewrote the unsent fields")
            self.assertEqual(len(reads),3)
            self.assertEqual(store.threads(), [])
            self.assertEqual(writes, [])
            b.act("$('newForm').querySelector('button').click()")
            b.expect("!threadBusy&&!!active&&$('notice').textContent==='已新建会话。'",
                     "new explicit create did not acknowledge its destination")
            self.assertEqual([r['title'] for r in store.threads()], ['Synthetic new work'])
            self.assertEqual(writes, [(BASE + "/threads", 200)])


if __name__ == "__main__":
    private_display()
    main(defaultTest="FirstOverviewReconnect",verbosity=2)
