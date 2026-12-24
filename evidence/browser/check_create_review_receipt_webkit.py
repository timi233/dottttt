"""Private real WebKitGTK + loopback/SQLite approval-create receipt evidence.

Run: bash evidence/mobile/run_webkit_relay_draft.sh review-create-receipt
Synthetic drafts only; never approve or write a file.
"""
import json
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class ReviewCreation(DashboardPollWebKit):
    def prepare(self, area):
        action = area == "actions"
        form = "actionForm" if action else "draftForm"
        fields = {"actionTitle": "  Synthetic 预览  ", "actionText": "# Original\n中文 <> ⛳"} if action else {
            "draftText": "  Synthetic 原草稿  "}
        selector = f"#{form} button[type=submit]"
        self.b.act(f"document.querySelector('#{form}').closest('details').open=true")
        self.fill(fields)
        return fields, selector

    def fill(self, fields):
        for key, value in fields.items():
            self.b.act(f"{{const f=document.getElementById({json.dumps(key)});"
                       f"f.value={json.dumps(value)};f.dispatchEvent(new Event('input',{{bubbles:true}}));}}")

    def expect_fields(self, fields, label):
        self.b.expect(" && ".join(f"document.getElementById({json.dumps(k)}).value==={json.dumps(v)}"
                                 for k, v in fields.items()), label)

    def check_late(self, area):
        action = area == "actions"
        fields, selector = self.prepare(area)
        newer = {k: "Next unsent " + k for k in fields}
        enter, release = Event(), Event()
        writes = []
        original = Handler.reply

        def hold(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/" + area:
                self.assertEqual(status, 200)
                writes.append(body)
                enter.set()
                if not release.wait(20):
                    raise AssertionError("fixture POST reply never released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", hold):
            try:
                self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
                self.held(enter)
                self.expect_fields(fields, "pending original must survive")
                self.fill(newer)
                self.expect_fields(newer, "second draft typed")
                self.pause_list.set()
                release.set()
                self.held(self.list_held)
                # A blocked GET cannot erase new editor data, delay release,
                # or hide the exact creation receipt delivered before it.
                self.expect_fields(newer, "late receipt erased next unsent draft")
                label = "仅生成了预览，未写入文件。" if action else "草稿已进入审批队列。"
                self.b.expect(f"document.querySelector('#notice').textContent.includes({json.dumps(label)}) && "
                              "document.querySelector('#notice').textContent.includes('尚未提交') && "
                              f"!document.querySelector({json.dumps(selector)}).disabled",
                              "verified creation did not release form independently of list refresh")
                [receipt] = writes
                card = "data-action-id" if action else "data-draft-id"
                css = f"#{area} li[{card}='{receipt['id']}']"
                value = fields["actionText"] if action else fields["draftText"].strip()
                self.b.expect(f"document.querySelector({json.dumps(css)}).textContent.includes({json.dumps(value)})",
                              "committed exact review isn't visible")
                self.assertFalse(self.release_list.is_set())
            finally:
                release.set()
                self.release_list.set()
            self.b.expect("document.querySelector('#notice').textContent.includes('其他变化暂未核对')",
                          "list failure must not replace the verified receipt")
        [row] = self.api.request(BASE)[area]
        self.assertEqual(row, writes[0])
        self.assertEqual(row["state"], "pending")
        if action:
            self.assertEqual(row["text"], fields["actionText"])
            self.assertEqual(row["title"], fields["actionTitle"].strip())
            self.assertIsNone(row["written_at"])
            self.assertFalse(self.srv.assistant.actions.root.exists())
        self.assertEqual(len(writes), 1)

    def check_invalid(self, area):
        action = area == "actions"
        fields, selector = self.prepare(area)
        writes = []
        original = Handler.reply

        def wrong(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/" + area:
                self.assertEqual(status, 200)
                writes.append(body)
                # Actual storage is intact, but the transported receipt is
                # wrong. The browser must not infer identity or clear a draft.
                body = {**body, **({"binding": "a" * 64} if action else {"text": "Wrong fixture receipt"})}
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", wrong):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认') && "
                          "document.querySelector('#notice').textContent.includes('不要重复提交') && "
                          f"!document.querySelector({json.dumps(selector)}).disabled",
                          "invalid receipt was not rejected")
            self.expect_fields(fields, "invalid receipt discarded original")
            self.assertEqual(len(writes), 1)
            self.b.act("window.testPoll()")
            r = writes[0]
            card = "data-action-id" if action else "data-draft-id"
            css = f"#{area} li[{card}='{r['id']}']"
            self.b.expect(f"!!document.querySelector({json.dumps(css)})",
                          "read-only refresh cannot find the stored record")
            self.expect_fields(fields, "refresh erased preserved form")
            self.b.act("window.repeatQuestion='';window.confirm=q=>{window.repeatQuestion=q;return false}")
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("window.repeatQuestion.includes('另建一条')", "repeat unknown creation lacks explicit new-copy decision")
            self.assertEqual(len(writes),1)

        [row] = self.api.request(BASE)[area]
        self.assertEqual(row, writes[0])
        self.assertEqual("pending", row["state"])
        if action:
            self.assertIsNone(row["written_at"])
            self.assertFalse(self.srv.assistant.actions.root.exists())

    def test_stale_list_after_exact_draft_receipt(self):
        fields, selector = self.prepare("drafts")
        writes, list_count = [], []
        original = Handler.reply

        def stale(handler, status, body, html=False):
            if handler.server is self.srv:
                if handler.command == "POST" and handler.path == BASE + "/drafts":
                    writes.append(body)
                elif handler.command == "GET" and handler.path == BASE and writes:
                    list_count.append(1)
                    if len(list_count) == 1:
                        body = {**body, "drafts": []}
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", stale):
            self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
            self.b.expect("document.querySelector('#notice').textContent==='草稿已进入审批队列。' && "
                          "document.querySelector('#listSyncStatus').textContent.includes('暂未核对完整') && "
                          "document.querySelector('#draftText').value==='' && "
                          "document.querySelector('#drafts li[data-draft-id]')?.textContent.includes('Synthetic 原草稿')",
                          "stale successful GET erased the proved receipt or hid list warning")
            [r] = writes
            css = f"#drafts li[data-draft-id='{r['id']}']"
            self.b.act("window.testPoll()")
            self.b.expect("document.querySelector('#listSyncStatus').textContent==='' && "
                          f"!!document.querySelector({json.dumps(css)})",
                          "matching fresh read didn't clear only the list warning")
        self.assertEqual(self.api.request(BASE)["drafts"], writes)

    def test_timeout_preserves_original_without_repost(self):
        fields, selector = self.prepare("drafts")
        enter, release = Event(), Event()
        writes = []
        original = Handler.reply

        def held(handler, status, body, html=False):
            if handler.server is self.srv and handler.command == "POST" and handler.path == BASE + "/drafts":
                writes.append(body);enter.set()
                if not release.wait(30):
                    raise AssertionError("fixture POST not released")
            return original(handler, status, body, html)

        with patch.object(Handler, "reply", held):
            try:
                self.b.act(f"document.querySelector({json.dumps(selector)}).click()")
                self.held(enter)
                self.b.expect(f"document.querySelector({json.dumps(selector)}).disabled",
                              "unconfirmed write must keep submit disabled")
                self.b.spin(6)
                self.b.expect("document.querySelector('#notice').textContent.includes('创建未确认') && "
                              f"!document.querySelector({json.dumps(selector)}).disabled",
                              "bounded receipt wait did not return control")
                self.expect_fields(fields, "aborted receipt cleared draft")
                self.assertEqual(len(writes),1)
                self.b.act("window.testPoll()")
                self.b.expect("document.querySelector('#drafts li[data-draft-id]')?.textContent.includes('Synthetic 原草稿')",
                              "read-only refresh missed durable row")
                self.expect_fields(fields, "read refresh cleared draft")
            finally:
                release.set()
        self.assertEqual(self.api.request(BASE)["drafts"], writes)

    def test_draft_late(self):
        self.check_late("drafts")

    def test_action_late(self):
        self.check_late("actions")

    def test_draft_mismatched(self):
        self.check_invalid("drafts")

    def test_action_mismatched(self):
        self.check_invalid("actions")


if __name__ == "__main__":
    private_display()
    suite = unittest.TestSuite(ReviewCreation(n) for n in (
        "test_draft_late", "test_action_late", "test_draft_mismatched", "test_action_mismatched",
        "test_stale_list_after_exact_draft_receipt", "test_timeout_preserves_original_without_repost"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
