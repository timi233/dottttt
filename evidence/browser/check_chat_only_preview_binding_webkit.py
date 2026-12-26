"""Chat-only fallback belongs to the one draft that actually reached preview.

Private WebKitGTK + ordinary HTTP service/SQLite; no model or device.
"""
from contextlib import contextmanager
import json
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Harness
from server import Handler


ORIGINAL = "帮我记录一个跟进：整理合成样稿"
REPLACEMENT = "帮我记个跟进：校对合成样本；下一步：对照签收表"


class ChatOnlyPreviewBinding(TestCase):
    setUp = _Harness.setUp
    held = _Harness.held

    def edit(self, text, *, notify=True):
        p = "$('prompt')"
        self.b.act(f"{p}.focus();{p}.value={json.dumps(text)};" +
                   (f"{p}.dispatchEvent(new Event('input',{{bubbles:true}}));" if notify else ""))

    @contextmanager
    def observe(self, hold=False):
        preview, release, writes = Event(), Event(), []
        previous = Handler.reply
        def reply(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST":
                writes.append((handler.path, status))
                if handler.path.endswith("/proposals") and not preview.is_set():
                    self.assertEqual(body["status"], "clarify")
                    preview.set()
                    if hold and not release.wait(15):
                        raise AssertionError("preview delivery fixture not released")
            return previous(handler, status, body, html)
        self.release.set()
        with patch.object(Handler, "reply", reply):
            try:
                self.edit(ORIGINAL)
                self.b.act("$('send').click()")
                self.held(preview)
                yield release, writes
            finally:
                release.set()

    def test_late_clarification_cannot_send_changed_draft_as_chat(self):
        with self.observe(hold=True) as (release, writes):
            self.edit(REPLACEMENT)
            release.set()
            self.b.expect("!sending", "original preflight did not settle")
            # Normal user chooses the fallback if the app displays it.
            self.b.act("if(!$('chatOnly').hidden)$('chatOnly').click()")
            self.b.expect("!sending", "fallback click did not settle")
            self.assertEqual(self.turns, [], "stale clarification sent a different draft as ordinary chat")
            self.b.expect("$('chatOnly').hidden&&$('prompt').value===" + json.dumps(REPLACEMENT),
                          "stale fallback exposed for a different draft")
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!$('proposalTray').hidden&&$('proposalList').textContent.includes('对照签收表')",
                          "new draft failed ordinary proposal preview")
            thread, = self.api.request(BASE)["threads"]
            path = BASE + "/threads/" + thread["id"]
            self.assertEqual([p for p, _ in writes], [BASE + "/threads", path + "/proposals", path + "/proposals"])
            self.assertEqual([r["text"] for r in self.api.request(path)["messages"] if r["role"] == "user"], [REPLACEMENT])
            proposals = self.api.request(path + "/proposals")["proposals"]
            self.assertEqual([(r["state"],r["payload"]["next_step"]) for r in proposals], [("pending", "对照签收表")])
            self.assertFalse(self.api.request(BASE)["followups"])

    def test_edit_after_clarification_retires_fallback(self):
        with self.observe() as (_, writes):
            self.b.expect("!sending&&!$('chatOnly').hidden", "matching clarification missing")
            self.edit(REPLACEMENT)
            self.b.expect("$('chatOnly').hidden", "fallback remained after editing")
            self.assertFalse(self.turns)
            self.assertEqual(len(writes), 2)

    def test_click_rechecks_raw_value_even_without_input_event(self):
        with self.observe() as (_, writes):
            self.b.expect("!sending&&!$('chatOnly').hidden", "matching clarification missing")
            self.edit(REPLACEMENT, notify=False)
            self.b.act("$('chatOnly').click()")
            self.b.expect("!sending", "click did not settle")
            self.assertFalse(self.turns, "stale click transmitted a draft which never reached preview")
            self.assertEqual(len(writes), 2)

    def test_matching_clarification_still_allows_one_explicit_chat_turn(self):
        with self.observe() as (_, writes):
            self.b.expect("!sending&&!$('chatOnly').hidden", "matching clarification missing")
            self.assertFalse(self.turns)
            self.b.act("$('chatOnly').click()")
            self.b.expect("!sending&&$('prompt').value===''&&$('messages').querySelector('.human p')?.textContent===" +
                          json.dumps(ORIGINAL), "explicit unchanged chat received no ordinary receipt")
            thread, = self.api.request(BASE)["threads"]
            path = BASE + "/threads/" + thread["id"]
            self.assertEqual([p for p,_ in writes], [BASE + "/threads", path + "/proposals", path + "/turns"])
            self.assertEqual(self.api.request(path + "/proposals")["proposals"], [])

    def test_no_chat_fallback_after_committed_proposal_loses_its_receipt(self):
        prev, writes = Handler.reply, []
        def drop(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST":
                writes.append(handler.path)
                if handler.path.endswith("/proposals"):
                    self.assertEqual((status, body["status"]), (200, "proposal"))
                    return prev(handler, 503, {"error": "synthetic interrupted receipt"})
            return prev(handler, status, body, html)
        self.release.set()
        with patch.object(Handler, "reply", drop):
            self.edit(REPLACEMENT)
            self.b.act("$('send').click()")
            self.b.expect("!sending&&!$('proposalTray').hidden&&$('proposalNotice').textContent.includes('synthetic interrupted receipt')",
                          "actual committed proposal absent from passive read")
            self.b.act("if(!$('chatOnly').hidden)$('chatOnly').click()")
            self.b.expect("!sending", "fallback did not settle")
            self.assertFalse(self.turns, "unknown write receipt offered a duplicate ordinary chat")
            thread, = self.api.request(BASE)["threads"]
            path = BASE + "/threads/" + thread["id"]
            self.assertEqual(writes, [BASE + "/threads", path + "/proposals"])
            self.assertEqual([r["text"] for r in self.api.request(path)["messages"] if r["role"] == "user"], [REPLACEMENT])
            self.assertEqual([r["state"] for r in self.api.request(path + "/proposals")["proposals"]], ["pending"])
            self.assertFalse(self.api.request(BASE)["followups"])
