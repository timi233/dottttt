"""Background list GET failure vs a committed chat POST in a real WebKitGTK window.

Opt-in: run this module under unittest with a private Linux X11 display and
a fresh loopback-only netns (DOT_TEST_PARENT_NETNS). No model or remote service.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from server import Handler
from test_task_alerts import running_httpd


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY")
                     and os.environ.get("DOT_TEST_PARENT_NETNS"), "private Linux X11 and loopback required")
class DashboardPollWebKit(unittest.TestCase):
    def setUp(self):
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        from evidence.mobile.run_webkit_relay_draft import Browser
        loopback_only_linux()
        stack = self.enterContext(ExitStack())
        folder = Path(stack.enter_context(TemporaryDirectory()))
        cert = folder / "leaf.pem"
        # Browser's ephemeral context expects a fixture certificate. The stock
        # desktop product itself serves its ordinary interface over loopback HTTP.
        subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=Disposable WebKit test", "-keyout", str(folder / "key"),
                        "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        self.srv = stack.enter_context(running_httpd(folder / "assistant.sqlite"))
        self.api = AssistantAPI(self.srv.server_port)
        self.turns = []
        self.drop, self.pause_list, self.list_held, self.turn_held = (Event() for _ in range(4))
        self.release, self.release_list = Event(), Event()
        original = Handler.reply

        def reply(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.path == "/assistant" and html and handler.command == "GET":
                    # Schedule the actual ten-second callback under explicit
                    # test control; no replacement for refresh, fetch or UI.
                    clock = (b"const nativeInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>{"
                             b"if(ms===10000){window.testPoll=()=>fn(...args);return 0;}"
                             b"return nativeInterval(fn,ms,...args);};")
                    body = body.replace(b"'use strict';", b"'use strict';" + clock, 1)
                elif handler.path == BASE and handler.command == "GET":
                    if self.pause_list.is_set():
                        self.pause_list.clear()
                        self.list_held.set()
                        if not self.release_list.wait(20):
                            raise AssertionError("held list not released")
                        status, body = 503, {"error": "synthetic delayed list outage"}
                    elif self.drop.is_set():
                        status, body = 503, {"error": "synthetic list outage"}
                elif handler.command == "POST" and handler.path.endswith("/turns"):
                    # reply() follows the real SQLite write. Keep its valid
                    # HTTP 200 pending while an independent dashboard GET fails.
                    self.turns.append((handler.path, status))
                    self.turn_held.set()
                    if not self.release.wait(20):
                        raise AssertionError("held turn not released")
            return original(handler, status, body, html)

        stack.enter_context(patch.object(Handler, "reply", reply))
        stack.callback(self.release.set)
        stack.callback(self.release_list.set)
        self.b = Browser(stack, cert)
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect("document.querySelector('#send:not(:disabled)') && window.testPoll", "stock chat ready")

    def held(self, event):
        end = monotonic() + 6
        while not event.is_set() and monotonic() < end:
            self.b.spin(.025)
        self.assertTrue(event.is_set(), "expected real HTTP response did not reach the boundary")

    def test_background_outage_during_first_turn_is_not_a_failed_chat(self):
        b = self.b
        b.act("document.querySelector('#prompt').value='Synthetic first';document.querySelector('#send').click()")
        self.held(self.turn_held)
        self.drop.set()
        b.act("window.testPoll()")
        # On the unfixed version this reached the connection warning. Release
        # the original turn in either case, so the assertion tests the receipt.
        b.expect("document.querySelector('#notice').textContent.includes('连接中断') || "
                 "!!document.querySelector('#listSyncStatus')?.textContent", "503 delivered during committed turn")
        self.release.set()
        b.expect("document.querySelector('#messages .human p')?.textContent==='Synthetic first' && "
                 "document.querySelector('#prompt').value==='' && !document.querySelector('#send').disabled",
                 "exact first-turn receipt released composer")
        self.assertEqual(len(self.turns), 1)
        path, status = self.turns[0]
        self.assertEqual(status, 200)
        rows = self.api.request(path.removesuffix("/turns"))["messages"]
        self.assertEqual([m["text"] for m in rows if m["role"] == "user"], ["Synthetic first"])
        b.expect("document.querySelector('#notice').textContent==='' && "
                 "document.querySelector('#listSyncStatus[role=status]')?.textContent.includes('列表暂未刷新')",
                 "real POST receipt and passive list outage have independent visible states")

    def test_list_only_outage_and_stale_failure_after_recovery_do_not_replace_action(self):
        b = self.b
        b.act("document.querySelector('#send').click()")
        b.expect("document.querySelector('#notice').textContent==='请先输入消息。'", "actual unrelated action")
        self.drop.set()
        b.act("window.testPoll()")
        b.expect("document.querySelector('#listSyncStatus')?.textContent.includes('列表暂未刷新') && "
                 "document.querySelector('#notice').textContent==='请先输入消息。'", "list-only failure still visible")
        self.drop.clear()
        self.pause_list.set()
        b.act("window.testPoll().then(()=>window.olderListSettled=true)")
        self.held(self.list_held)
        b.act("document.dispatchEvent(new Event('visibilitychange'))")
        b.expect("document.querySelector('#listSyncStatus').textContent===''", "newer successful snapshot")
        self.release_list.set()
        b.expect("window.olderListSettled===true && document.querySelector('#listSyncStatus').textContent==='' && "
                 "document.querySelector('#notice').textContent==='请先输入消息。'",
                 "older 503 cannot undo newer recovery or erase the other action")
        self.assertFalse(self.turns)
