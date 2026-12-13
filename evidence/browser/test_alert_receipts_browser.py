"""CHROME=/existing/chromium PYTHONPATH=. python -B evidence/browser/test_alert_receipts_browser.py

Only isolated loopback guest sessions and synthetic offline tasks.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import BASE
import test_task_alerts as fixtures
from evidence.browser.test_proactive_crash_browser import browser_tab


class AlertReceipts(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.port = self.enterContext(fixtures.running_service(folder / "alerts.sqlite"))
        self.api = fixtures.TaskAlertsTests()
        self.first = self.complete()
        self.second = self.complete()
        pw = self.enterContext(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        self.page, origin = self.enterContext(browser_tab(browser, self.port))
        self.feed = origin + BASE
        self.writes = []
        self.page.on("request", lambda req: self.writes.append(req.post_data_json)
                     if req.url == self.feed + "/alerts" and req.method == "POST" else None)
        self.page.goto(origin + "/assistant")
        expect(self.page.locator("#alertCount")).to_have_text("(2)")

    def complete(self):
        key = self.api.new_task(self.port, label="合成同名任务")
        self.api.upload(self.port, key)
        self.api.outcome(self.port, key, "complete")
        return key

    def card(self, key):
        return self.page.locator("#alerts li").filter(has=self.page.locator(f'a[href="/#task={key}"]'))

    def mark(self, key):
        return self.card(key).get_by_role("button", name="标为已读", exact=True)

    def test_ack_survives_late_snapshot_and_failed_refresh(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 650})
        held = []

        def snapshot(route):
            # Capture an actual pre-click response. The next GET cannot reach the UI.
            if not held:
                held.append((route, route.fetch(timeout=4000, max_redirects=0)))
            else:
                route.abort("aborted")

        page.route(self.feed, snapshot)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        with page.expect_event("requestfailed", predicate=lambda req: req.url == self.feed, timeout=5000):
            self.mark(self.first).click()
        self.assertEqual([r["task_id"] for r in self.api.alerts(self.port)], [self.second])
        self.assertEqual(len(held[0][1].json()["alerts"]), 2)
        with page.expect_request_finished(lambda r: r.url == self.feed):
            held[0][0].fulfill(response=held[0][1])
        expect(page.locator("#alertCount")).to_have_text("(1)", timeout=1500)
        expect(page.locator("#notice")).to_contain_text("通知已标记为已读。")
        expect(self.card(self.first)).to_have_count(0)
        expect(self.card(self.second)).to_be_visible()
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True}])

    def test_keyboard_target_survives_new_alert_without_selecting_a_different_one(self):
        page = self.page
        target = self.mark(self.first)
        target.focus()
        node = target.element_handle()
        third = self.complete()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#alertCount")).to_have_text("(3)")
        self.assertTrue(node.evaluate("e => e === document.activeElement"))
        page.keyboard.press("Enter")
        expect(page.locator("#alertCount")).to_have_text("(2)")
        expect(page.locator("#alertPanel summary")).to_be_focused()
        page.keyboard.press("Enter")
        self.assertEqual({r["task_id"] for r in self.api.alerts(self.port)}, {self.second, third})
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True}])

    def test_malformed_receipt_does_not_mark_or_repeat(self):
        page = self.page
        page.route(self.feed + "/alerts", lambda route: route.fulfill(json={"ok": False}))
        with page.expect_request_finished(lambda req: req.url == self.feed, timeout=5000):
            self.mark(self.first).click()
        expect(page.locator("#notice")).to_have_text("已读操作未确认。这条通知仍在未读列表中。", timeout=1500)
        expect(page.locator("#alertCount")).to_have_text("(2)")
        expect(self.card(self.first)).to_be_visible()
        self.assertEqual(len(self.api.alerts(self.port)), 2)
        self.assertEqual(self.writes, [{"id": "task:" + self.first, "dismiss": True}])


if __name__ == "__main__":
    main()
