"""An ordinary Web edit receipt is not proof that a mutable note is still current."""
import json
import os
import sys
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from assistant_store import memory_match
from evidence.browser import test_dashboard_poll_receipt_webkit as web
from server import Handler

ROUTE = BASE + "/memory"
ORIGINAL = "合成样张：蓝色"
EDIT = "合成样张：绿色"


@unittest.skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY")
                     and os.environ.get("DOT_TEST_PARENT_NETNS"), "private WebKitGTK and loopback required")
class LateWebMemoryEdit(unittest.TestCase):
    setUp = web.DashboardPollWebKit.setUp
    held = web.DashboardPollWebKit.held

    def poll(self):
        self.b.act("window.pendingPoll=true; window.testPoll().then(()=>window.pendingPoll=false)")
        self.b.expect("!window.pendingPoll", "dashboard read did not finish")

    def race(self, latest, observe_intermediate=False, unchanged=False):
        neighbor = self.api.request(ROUTE, {"text": ORIGINAL})
        original = self.api.request(ROUTE, {"text": ORIGINAL})
        ident = original["id"]
        self.poll()
        self.b.act("document.getElementById('memPanel').open=true")
        gate, release = Event(), Event()
        browser_writes = []
        old = Handler.reply

        def reply(h, status, body, html=False):
            if (h.server is self.srv and h.command == "POST" and h.path == ROUTE and
                    "AppleWebKit" in h.headers.get("User-Agent", "")):
                browser_writes.append((status, body))
                gate.set()
                if not release.wait(15):
                    raise AssertionError("held committed browser edit was not released")
            return old(h, status, body, html)

        with patch.object(Handler, "reply", reply):
            try:
                self.b.act("window.prompt=()=>" + json.dumps(EDIT) + "; "
                           "document.querySelector('[data-memory-id=\""+ident+"\"] button').click()")
                self.held(gate)
                if observe_intermediate:
                    self.poll()
                    self.b.expect("document.querySelector('#memory li p').textContent===" + json.dumps(EDIT),
                                  "committed edit did not reach dashboard")
                if not unchanged:
                    change = {"text": latest} if latest is not None else {"delete": True}
                    self.api.request(ROUTE, {"id": ident, "if_match": memory_match(ident, EDIT), **change})
                self.poll()
                expected = ([{**original, "text": latest}] if latest is not None else []) + [neighbor]
                expected_js = json.dumps([[r["id"], r["text"]] for r in expected], ensure_ascii=False)
                visible = "JSON.stringify(Array.from(document.querySelectorAll('#memory [data-memory-id]')," \
                          "r=>[r.dataset.memoryId,r.querySelector('p').textContent]))===JSON.stringify(" + expected_js + ")"
                self.b.expect(visible, "newer actual database state never reached browser")
                # Ordinary reconciliation is best-effort. A failed follow-up GET
                # must not leave the old note displayed until a future poll.
                self.drop.set()
            finally:
                release.set()
            self.b.expect("!document.getElementById('memLookupRun').disabled && "
                          "document.getElementById('notice').textContent.includes('暂未核对')",
                          "late edit/read outage did not settle")
            self.b.expect(visible, "acknowledged older edit displaced the newer observed note")
            self.b.expect("document.getElementById('notice').textContent.startsWith('记忆已更新。')==="
                          + json.dumps(unchanged), "current state and historical acknowledgement were conflated")
        self.drop.clear()
        self.assertEqual(browser_writes, [(200, {**original, "text": EDIT})])
        self.assertEqual(self.api.request(BASE)["memory"], expected)

    def test_late_receipt_cannot_restore_deleted_note(self):
        self.race(None)

    def test_late_receipt_cannot_overwrite_newer_body(self):
        self.race("合成样张：最终金色")

    def test_late_receipt_cannot_overwrite_intentional_revert(self):
        self.race(ORIGINAL, observe_intermediate=True)

    def test_matching_live_read_still_confirms_the_edit_after_refresh_outage(self):
        self.race(EDIT, unchanged=True)
