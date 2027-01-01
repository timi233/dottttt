"""Read-only recovery of an older review must not consume a later identical editor."""
import socket
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as Fixture
from server import Handler


class EditorIdentity(TestCase):
    setUp = Fixture.setUp

    def exercise(self, area, prefix, reload_page=False):
        b = self.b
        real = Handler.reply
        writes, reads = [], []
        text = "第二份相同的草稿"

        def lose_first_reply(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path.startswith("/api/"):
                    writes.append((handler.path, status, body))
                    if len(writes) == 1 and handler.path == BASE + "/" + area:
                        handler.connection.shutdown(socket.SHUT_RDWR)
                        handler.close_connection = True
                        return
                elif handler.command == "GET" and handler.path.startswith(BASE + "/" + area + "/"):
                    reads.append((handler.path, status))
            return real(handler, status, body, html)

        def setup_editor():
            b.act(f"$('{prefix}Panel').open=true;window.box=$('{prefix}Text');"
                  "window.insert=t=>{box.focus();box.select();document.execCommand('insertText',false,t)};"
                  "window.save=()=>box.form.querySelector('[type=submit]').click();"
                  "$('actionTitle').value='合成预览'")

        with patch.object(Handler, "reply", lose_first_reply), \
             patch("server.ask_model", side_effect=AssertionError("no inference")) as model:
            setup_editor()
            b.act(f"insert('{text}');save()")
            b.expect("$('notice').textContent.includes('创建未确认')", "lost real committed receipt")
            [(_, status, old)] = writes
            self.assertEqual(status, 200)
            if reload_page:
                b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
                b.expect(f"state.ready && !$('{prefix}ReviewPending').hidden && $('{prefix}Text').value===''",
                         "reload did not restore just the pointer")
                setup_editor()

            # Two separate WebKit edits: a new draft can end up byte-identical.
            b.act(f"insert('准备另一份');insert('{text}');box.setSelectionRange(1,4,'backward')")
            self.assertEqual((len(writes), reads), (1, []))
            b.act(f"$('{prefix}ReviewCheck').click()")
            b.expect(f"$('{prefix}ReviewPending').hidden && $('notice').textContent.includes('已按原编号核对')",
                     "read-only reconciliation missing")
            self.assertEqual(reads, [(BASE + "/" + area + "/" + old["id"] + "/epoch/" +
                                      self.srv.assistant._memory_create_epoch, 200)])
            self.assertEqual(len(writes), 1)
            b.expect(f"box.value==='{text}' && box.selectionStart===1 && box.selectionEnd===4 && "
                     "box.selectionDirection==='backward' && $('notice').textContent.includes('尚未提交')",
                     "old receipt erased a separately edited identical draft or its selection")
            b.act("save()")
            b.expect("box.value===''", "explicit creation did not consume its own unchanged draft")
            self.assertEqual([(path, code) for path, code, _ in writes], [(BASE + "/" + area, 200)] * 2)
            rows = self.api.request(BASE)[area]
            self.assertEqual(len(rows), 2)
            self.assertEqual(len({row['id'] for row in rows}), 2)
            self.assertTrue(all((row["text"], row["state"]) == (text, "pending") for row in rows))
            self.assertFalse(self.srv.assistant.actions.root.exists())
            model.assert_not_called()

    def test_identical_draft_after_lost_receipt(self):
        self.exercise("drafts", "draft")

    def test_retyped_identical_preview_after_reload(self):
        self.exercise("actions", "action", reload_page=True)


if __name__ == "__main__":
    private_display()
    main(defaultTest="EditorIdentity", verbosity=2)
