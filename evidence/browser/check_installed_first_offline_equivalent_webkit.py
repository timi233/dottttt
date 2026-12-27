"""Linux WebKitGTK source equivalent; not installed Windows/CDP evidence."""
from contextlib import ExitStack, closing
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import AssistantAPI as LocalClient
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.installed_first_offline_flow import (BASE, FIRST, LATER, OFFLINE, RAW_OK, RAW_LOST,
                                                         exact_receipt, verify_sqlite)
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


class Equivalent(TestCase):
    def test_reopened_owner_distinct_pairs_and_exact_manual_read(self):
        loopback_only_linux()
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "assistant.sqlite"
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=Disposable WebKit test", "-keyout", str(folder / "key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            with running_httpd(db) as seed:
                api = LocalClient(seed.server_port)
                previous = api.request(BASE + "/threads", {"title": "Existing synthetic transcript"})["id"]
                old_history = api.chat(previous, "Existing synthetic text")["messages"]
            with ExitStack() as stack:
                server = stack.enter_context(running_httpd(db))
                api = LocalClient(server.server_port)
                before = api.request(BASE)
                self.assertTrue(before["first_offline_turn_enabled"])
                b = Browser(stack, cert)
                b.navigate(f"http://127.0.0.1:{server.server_port}/assistant")
                b.expect("active===" + json.dumps(previous) + "&&$('messages').textContent.includes('Existing synthetic text')",
                         "real old thread opened after service restart")
                posts, reads, replies, drops = [], [], [], []
                handle, reply = AssistantAPI.handle, Handler.reply

                def observed(service, method, path, payload=None):
                    if service is server.assistant:
                        if method == "POST":
                            posts.append((path, dict(payload)))
                        elif path.startswith(FIRST + "/"):
                            reads.append(path)
                    return handle(service, method, path, payload)

                def fault(h, status, body, *args, **kwargs):
                    if h.server is server and h.command == "POST" and h.path == FIRST:
                        replies.append((status, body))
                        if len(replies) == 2 and status == 200:
                            drops.append(status)
                            h.close_connection = True
                            return
                    return reply(h, status, body, *args, **kwargs)

                def new(raw):
                    b.act("document.querySelector('#threads button[data-thread-id=\"" + previous + "\"]').click()")
                    b.expect("active===" + json.dumps(previous), "previous conversation selected")
                    b.expect("!$('newDraft').hidden&&!$('newDraft').disabled", "user-facing new composer available")
                    b.act("$('newDraft').focus()")
                    keypress(b, 0xff0d)
                    b.expect("active===null&&!$('firstOfflineSend').hidden&&!$('firstOfflineSend').disabled",
                             "new composer retains independent scope")
                    b.act("$('prompt').value=" + json.dumps(raw) + ";$('prompt').dispatchEvent(new Event('input'))")

                def same_pair(text, editor, started):
                    b.expect("[...$('messages').querySelectorAll('.bubble p')].map(n=>n.textContent).join('\\n')===" +
                             json.dumps(text + "\n" + OFFLINE) + "&&$('prompt').value===" + json.dumps(editor) +
                             "&&$('firstOfflineRecovery').hidden", "exact visible user/assistant pair and editor")
                    elapsed = monotonic() - started
                    self.assertLessEqual(elapsed, 5, "original first-send/readback five-second gate")
                    return elapsed

                with patch.object(AssistantAPI, "handle", observed), patch.object(Handler, "reply", fault), \
                     patch.object(AssistantAPI, "_model_response", side_effect=AssertionError("no model")) as model:
                    new(RAW_OK)
                    self.assertEqual(posts, [])
                    first_start = monotonic()
                    b.act("$('firstOfflineSend').focus()")
                    keypress(b, 0xff0d)
                    first = same_pair(RAW_OK.strip(), "", first_start)
                    one = exact_receipt(replies[0][1], posts[0][1], RAW_OK.strip())
                    new(RAW_LOST)
                    self.assertEqual([p for p, _ in posts], [FIRST])
                    b.act("$('firstOfflineSend').focus()")
                    keypress(b, 0xff0d)
                    b.expect("$('firstOfflineStatus').textContent.includes('没有确认是否已保存')&&$('send').disabled",
                             "committed second response lost, ordinary send withheld")
                    self.assertEqual(drops, [200])
                    self.assertEqual(reads, [])
                    b.act("$('prompt').value=" + json.dumps(LATER) + ";$('prompt').dispatchEvent(new Event('input'));"
                          "$('firstOfflineDetails').open=true")
                    b.expect("$('firstOfflineOriginal').textContent===" + json.dumps(RAW_LOST), "exact original in loss panel")
                    start = monotonic()
                    b.act("$('firstOfflineCheck').click()")
                    recovery = same_pair(RAW_LOST.strip(), LATER, start)
                    two = exact_receipt(replies[1][1], posts[1][1], RAW_LOST.strip())
                    self.assertEqual([p for p, _ in posts], [FIRST, FIRST])
                    self.assertEqual(reads, [FIRST + "/" + two.epoch + "/" + two.operation])
                    self.assertEqual(one.thread["title"], two.thread["title"])
                    self.assertNotEqual(one.thread["id"], two.thread["id"])
                    self.assertEqual({r["id"] for r in api.request(BASE)["threads"]},
                                     {previous, one.thread["id"], two.thread["id"]})
                    self.assertEqual(api.request(BASE + "/threads/" + previous)["messages"], old_history)
                    model.assert_not_called()
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as read:
                verify_sqlite(read, (one, two))
            print(f"Source WebKitGTK only: first {first:.3f}s, bound GET {recovery:.3f}s, 2 POST, 1 GET, "
                  "0 replay; cold SQLite exact same-title pair proof. CDP/Windows not exercised.")


if __name__ == "__main__":
    main(verbosity=2)
