"""Private WebKitGTK/XTest + real loopback server/SQLite; no user data or model.

Run: bash evidence/mobile/run_webkit_relay_draft.sh pending-offline-receipt
"""
from threading import Event
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import ctrl_enter, private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class PendingReceipt(DashboardPollWebKit):
    def test_read_only_check_of_still_inflight_post(self):
        key = self.api.request(BASE + "/threads", {"title": "Fixture receipt"})["id"]
        path = BASE + "/threads/" + key + "/turns"
        # A nonempty history is the case the old empty-history notice cannot cover.
        self.api.request(BASE + "/threads/" + key, {"text": "Earlier message"})
        self.b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        self.b.expect("document.querySelector('#messages').textContent.includes('Earlier message')", "fixture history")
        orig_handle, orig_reply = AssistantAPI.handle, Handler.reply
        enter, proceed = Event(), Event()
        posts, reads = [], []

        def hold_before_store(api, method, route, *args, **kw):
            if method == "POST" and route == path:
                posts.append(args[0].copy())
                enter.set()
                if not proceed.wait(30):
                    raise AssertionError("never released synthetic POST")
            return orig_handle(api, method, route, *args, **kw)

        def receipt_wire(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "GET" and handler.path.startswith(path + "/"):
                reads.append((handler.path, status))
                if len(reads) == 2 and status == 200:
                    # A real but wrong-text GET cannot release the composer.
                    turn = body["turn"]
                    body = {"turn": {**turn, "user_message": {**turn["user_message"], "text": "Other fixture"}}}
            return orig_reply(handler, status, body, html)

        raw = "  Receipt <b>literal</b>  "
        clean = raw.strip()
        b = self.b
        with patch.object(AssistantAPI, "handle", hold_before_store), patch.object(Handler, "reply", receipt_wire):
            try:
                b.act("const p=document.querySelector('#prompt');p.value='  Receipt <b>literal</b>  ';p.focus()")
                b.expect("document.activeElement.id==='prompt'", "focus")
                ctrl_enter(b.view)
                self.held(enter)
                b.expect("!document.querySelector('#checkTurnReceiptRow').hidden && "
                         "document.querySelector('#turnReceiptStatus').textContent.includes('正在等本机确认')",
                         "no truthful scoped pending panel while POST is unacknowledged")
                b.act("document.querySelector('#turnReceiptDetails summary').click()")
                b.expect("document.querySelector('#turnReceiptDetails').open && "
                         "document.querySelector('#turnReceiptOriginal').textContent==='Receipt <b>literal</b>' && "
                         "!document.querySelector('#turnReceiptOriginal b') && "
                         "document.querySelector('#prompt').value==='  Receipt <b>literal</b>  ' && "
                         "!document.querySelector('#messages').textContent.includes('Receipt') && "
                         "document.querySelector('#send').disabled", "pending text must not masquerade as saved")
                self.assertEqual(reads, [])  # Showing the panel does not poll or send.
                b.act("document.querySelector('#checkTurnReceipt').click()")
                b.expect("document.querySelector('#turnReceiptStatus').textContent.includes('还查不到') && "
                         "document.querySelector('#send').disabled && !document.querySelector('#messages').textContent.includes('Receipt')",
                         "not-yet-written GET must preserve pending state")
                self.assertEqual(len(posts), 1)
                proceed.set()
                self.held(self.turn_held)  # SQLite committed; original POST reply remains held.
                b.act("document.querySelector('#checkTurnReceipt').click()")
                b.expect("document.querySelector('#checkTurnReceipt').getAttribute('aria-disabled')==='false' && "
                         "document.querySelector('#send').disabled && !document.querySelector('#messages').textContent.includes('Receipt')",
                         "wrong-text read cannot confirm a turn")
                self.assertEqual(len(reads), 2)
                # Typing another draft is safe: confirming the original must not erase it.
                b.act("document.querySelector('#prompt').value='New unsent draft';document.querySelector('#checkTurnReceipt').click()")
                b.expect("document.querySelector('#notice').textContent.includes('无需重发') && "
                         "!document.querySelector('#send').disabled && document.querySelector('#checkTurnReceiptRow').hidden && "
                         "document.querySelector('#turnReceiptOriginal').textContent==='' && "
                         "document.querySelector('#prompt').value==='New unsent draft' && "
                         "[...document.querySelectorAll('#messages .human p')].filter(e=>e.textContent==='Receipt <b>literal</b>').length===1",
                         "only exact GET confirms; draft retained before POST response")
                self.assertFalse(self.release.is_set())
            finally:
                proceed.set()
                self.release.set()
            b.spin(.25)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["text"], clean)
        self.assertEqual(reads, [(path + "/" + posts[0]["id"], status) for status in (400, 200, 200)])
        rows = self.api.request(path.removesuffix("/turns"))["messages"]
        self.assertEqual([r["text"] for r in rows if r["role"] == "user"], ["Earlier message", clean])


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite([PendingReceipt("test_read_only_check_of_still_inflight_post")])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
