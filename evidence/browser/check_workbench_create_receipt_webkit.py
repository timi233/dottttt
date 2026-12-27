"""Actual Workbench creation receipt, without waiting for a task-list GET.

Uses only the disposable loopback service, SQLite, fixed synthetic text
provider and private WebKitGTK. It is not a Windows/real-model gate.
"""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


LABEL = "新建的合成任务"


class WorkbenchCreateReceiptWebKit(TestCase):
    def scenario(self, expected, bad=None):
        text_only = expected == 0
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15)
            # This synchronous, bounded stand-in is never an actual model call.
            provider_release = Event()
            def provider(*args):
                if not provider_release.wait(20):
                    raise AssertionError("fixture provider not released")
                return "Fixed synthetic text"
            stub = stack.enter_context(patch("server.ask_model", side_effect=provider if text_only else
                                              AssertionError("no inference")))
            service = stack.enter_context(running_httpd(folder / "assistant.sqlite",
                                                        model="fixture" if text_only else None))
            stack.callback(provider_release.set)
            api = AssistantAPI(service.server_port)
            old_id = api.request("/api/tasks", {"instruction": "原任务", "expected": None})["batch_id"]
            origin = f"http://127.0.0.1:{service.server_port}"
            wire, posts = [], []
            pause, arrived, release = Event(), Event(), Event()
            original = Handler.reply

            def reply(handler, status, body, html=False):
                if handler.server is service:
                    if handler.command == "GET" and handler.path == "/" and html:
                        clock = (b"const nativeInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>"
                                 b"ms===2500?(window.testWorkbenchPoll=()=>fn(...args),0):nativeInterval(fn,ms,...args);")
                        body = body.replace(b"'use strict';", b"'use strict';" + clock, 1)
                    elif handler.path == "/api/tasks":
                        if handler.command == "POST":
                            posts.append(status)
                            if status == 201:
                                wire.append(body)
                                if bad:
                                    body = {**body, **bad}
                        elif handler.command == "GET" and pause.is_set():
                            if not arrived.is_set():
                                # Captured before POST, materialized from SQLite.
                                arrived.set()
                                if not release.wait(20):
                                    raise AssertionError("fixture list was not released")
                            else:
                                # Distinguish an improper extra/follow-up list read.
                                posts.append("extra-list")
                                status, body = 503, {"error": "synthetic list unavailable"}
                return original(handler, status, body, html)

            stack.enter_context(patch.object(Handler, "reply", reply))
            stack.callback(release.set)
            b = Browser(stack, cert)
            b.navigate(origin + "/")
            b.expect(f"window.testWorkbenchPoll&&items.some(row=>row.batch_id==='{old_id}')&&"
                     f"document.querySelector('#textMode').hidden=== {str(not text_only).lower()}",
                     "stock workbench not ready")
            pause.set()
            b.act("window.testWorkbenchPoll()")
            deadline = monotonic() + 4
            while not arrived.is_set() and monotonic() < deadline:
                b.spin(.025)
            self.assertTrue(arrived.is_set(), "the real old list response was not held")
            start = monotonic()
            b.act("(()=>{const control=id=>document.getElementById(id);control('prompt').value=" + json.dumps(LABEL) + ";"
                  + ("control('textOnly').click();" if text_only else
                     ("control('count').value="+repr(str(expected))+";" if expected is not None else ""))
                  + "control('create').click()})()")
            deadline = monotonic() + 5
            while not wire and monotonic() < deadline:
                b.spin(.025)
            self.assertEqual(len(wire), 1, "real POST did not return one committed receipt")
            self.assertEqual((wire[0]["instruction"], wire[0]["expected"]), (LABEL, expected))
            if bad:
                b.expect("!document.querySelector('#create').disabled&&"
                         "document.querySelector('#createReceiptStatus').textContent.includes('可能已保存')&&"
                         "document.querySelector('#prompt').value===" + repr(LABEL) + "&&"
                         "document.querySelector('#detail').hidden&&selected===null",
                         "malformed 201 cleared draft, projected unverified receipt, or did not acknowledge uncertainty")
                self.assertLess(monotonic() - start, 8, "unknown receipt exceeded the end-to-end UI budget")
                self.assertEqual(posts, [201, "extra-list"])
            else:
                # Original 8-second UI gate is deliberately unchanged.
                b.expect("document.querySelector('#instruction').textContent===" + repr(LABEL) + "&&"
                         "!document.querySelector('#detail').hidden&&!document.querySelector('#new').disabled&&"
                         "document.querySelector('#prompt').value===''&&"
                         "document.querySelector('#state').textContent===" + repr("已排队" if text_only else "收集中"),
                         "exact durable POST receipt did not render while the old list was held")
                self.assertLess(monotonic() - start, 8, "exact receipt exceeded the end-to-end UI budget")
                self.assertFalse(release.is_set())
                self.assertEqual(posts, [201])
                self.assertEqual(len(wire), 1)
                ident = wire[0]["batch_id"]
                expected_count = "纯文本任务（无附件）" if text_only else (
                    "已就绪 0 / " + ("手动收齐" if expected is None else str(expected)))
                b.expect(f"selected==='{ident}'&&document.querySelector('#counts').textContent===" + repr(expected_count),
                         "task detail not bound to exact creation receipt")
                release.set()
                b.expect("!passiveRefreshPending", "held old list response did not settle")
                b.expect(f"selected==='{ident}'&&document.querySelector('#instruction').textContent===" + repr(LABEL),
                         "older task list discarded the newer create receipt")
            # The failed receipt branch may have created the task; never auto retry.
            self.assertEqual(len(wire), 1)
            self.assertEqual(wire[0]["instruction"], LABEL)
            self.assertEqual(wire[0]["expected"], expected)
            pause.clear()
            release.set()
            tasks = api.request("/api/tasks")["tasks"]
            self.assertEqual({row["batch_id"] for row in tasks}, {old_id, wire[0]["batch_id"]})
            self.assertEqual(sum(row["instruction"] == LABEL for row in tasks), 1)
            if not text_only:
                stub.assert_not_called()

    def test_pure_text_creation_is_visible_without_list_refresh(self):
        self.scenario(0)

    def test_collecting_creation_is_visible_without_list_refresh(self):
        self.scenario(2)

    def test_wrong_instruction_201_never_clears_draft_or_selects_task(self):
        self.scenario(None, {"instruction": "不是刚新建的内容"})


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
