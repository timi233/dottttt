"""Malformed count edits must not become durable manual-collection tasks."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


class WorkbenchCreateCount(TestCase):
    def test_incomplete_keyboard_count_is_not_the_optional_empty_value(self):
        private_display()
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no model")))
            service = stack.enter_context(running_httpd(folder / "assistant.sqlite"))
            api = AssistantAPI(service.server_port)
            posts = []
            original_reply = Handler.reply

            def observe(handler, status, body, html=False):
                if handler.server is service and handler.command == "POST" and handler.path == "/api/tasks":
                    posts.append(status)
                return original_reply(handler, status, body, html)

            stack.enter_context(patch.object(Handler, "reply", observe))
            b = Browser(stack, cert)
            b.navigate(f"http://127.0.0.1:{service.server_port}/")
            b.expect("el('modeBadge').textContent==='本机 · 离线核对'", "offline workbench did not load")
            b.act("el('prompt').value='检查合成附件';el('count').focus();document.execCommand('insertText',false,'-')")
            # A number input can display an incomplete keyboard edit even though
            # its HTML value is the empty string. Setting .value = '-' cannot
            # create the real editor state: WebKit would sanitize it to blank.
            b.expect("el('count').validity.badInput && el('count').value===''", "bad keyboard edit not present")
            b.act("el('create').click()")
            b.expect("!busy && (!el('detail').hidden || el('notice').textContent.includes('1–32'))",
                     "submission did not settle")
            self.assertEqual(posts, [], "an invalid optional count created a real task")
            self.assertEqual(api.request("/api/tasks")["tasks"], [])
            b.expect("el('count').validity.badInput && document.activeElement===el('count') && "
                     "el('prompt').value==='检查合成附件' && !el('compose').hidden", "correction not actionable")
            b.act("el('count').value='2';el('create').click()")
            b.expect("!busy && !el('detail').hidden && el('counts').textContent==='已就绪 0 / 2'",
                     "corrected count not respected")
            b.act("el('new').click();el('prompt').value='另一个合成任务';el('create').click()")
            b.expect("!busy && !el('detail').hidden && el('counts').textContent==='已就绪 0 / 手动收齐'",
                     "intentional empty count lost manual-collection mode")
            self.assertEqual(posts, [201, 201])
            self.assertCountEqual([(r["instruction"], r["expected"]) for r in api.request("/api/tasks")["tasks"]],
                                  [("检查合成附件", 2), ("另一个合成任务", None)])
            model.assert_not_called()


if __name__ == "__main__":
    main(verbosity=2)
