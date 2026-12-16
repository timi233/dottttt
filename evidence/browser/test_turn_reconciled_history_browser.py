"""A proven saved turn stays visible without waiting for a second history read."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, thread_path
from test_task_alerts import running_service


class ReconciledHistoryBrowser(unittest.TestCase):
    def test_verified_turn_survives_lagging_or_stale_secondary_history(self):
        for stale in (False, True):
            with self.subTest(lagging_history_is_stale=stale):
                self.exercise(stale)

    def test_explicit_receipt_check_can_recover_without_sending_again(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        with TemporaryDirectory(prefix="checked-turn-browser-") as tmp, running_service(
                Path(tmp) / "assistant.sqlite") as port, sync_playwright() as driver:
            api = AssistantAPI(port)
            thread = api.request(BASE + "/threads", {"title": "Original synthetic thread"})["id"]
            base = f"http://127.0.0.1:{port}"
            path = thread_path(thread)
            api.request(BASE + "/threads", {"title": "Other synthetic thread"})
            original = "Original message with a lost response"
            later = "A new unsent draft should remain"
            browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390, "height": 680})
            attempts, checks, held = [], [], []
            warnings = []
            page.on("pageerror", lambda error: warnings.append(str(error)))
            page.goto(base + "/assistant")
            page.get_by_role("button", name="Original synthetic thread", exact=True).click()
            expect(page.locator("#chatTitle")).to_have_text("Original synthetic thread")

            def first_reply_lost(route):
                if route.request.method == "POST":
                    attempts.append(route.request.post_data_json)
                    self.assertEqual(route.fetch().status, 200)
                    route.abort()
                else:
                    route.continue_()

            def status_outage_then_wrong_then_exact(route):
                checks.append(route.request.url)
                if len(checks) == 1:
                    route.fulfill(status=503, json={"error": "Synthetic local status outage"})
                elif len(checks) == 2:
                    # Preserve the exact text/thread; only the operation is wrong.
                    reply = route.fetch().json()
                    reply["turn"]["id"] = "a578cb97-c513-4a54-825a-6150817cee31"
                    route.fulfill(json=reply)
                elif len(checks) == 3:
                    held.append(route)
                else:
                    route.continue_()

            try:
                page.route(base + path + "/turns", first_reply_lost)
                page.route(base + path + "/turns/*", status_outage_then_wrong_then_exact)
                editor = page.locator("#prompt")
                editor.fill(original)
                page.keyboard.press("Control+Enter")
                expect(page.locator("#notice")).to_contain_text("不要重复发送")
                check = page.get_by_role("button", name="核对上一条消息是否已保存", exact=True)
                expect(check).to_be_enabled()
                expect(editor).to_have_value(original)
                check.click()
                expect(page.locator("#notice")).to_contain_text("还不能确认这条消息是否已保存")
                expect(check).to_be_enabled()
                expect(editor).to_have_value(original)
                with page.expect_request(lambda req: req.method == "GET" and req.url.startswith(
                        base + path + "/turns/")):
                    check.click()
                expect(check).to_be_disabled()
                page.get_by_role("button", name="Other synthetic thread", exact=True).click()
                expect(check).to_be_hidden()
                expect(editor).to_have_value("")
                page.get_by_role("button", name="Original synthetic thread", exact=True).click()
                # Switching away cancels the old read; a new explicit check can
                # be made immediately, without waiting for the previous timeout.
                expect(check).to_be_enabled(timeout=3000)
                editor.fill(later)
                check.click()
                expect(page.locator("#notice")).to_have_text("已核对：这条消息已经保存，无需重发。")
                expect(page.locator("#messages").get_by_text(original, exact=True)).to_have_count(1)
                expect(editor).to_have_value(later)
                expect(check).to_be_hidden()
                self.assertEqual(len(attempts), 1)
                self.assertEqual(checks, [base + path + "/turns/" + attempts[0]["id"]] * 4)
                rows = api.request(path)["messages"]
                self.assertEqual([row["text"] for row in rows if row["role"] == "user"], [original])
                self.assertFalse(warnings)
            finally:
                for route in held:
                    route.abort()
                browser.close()

    def exercise(self, stale):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        with TemporaryDirectory(prefix="saved-turn-browser-") as tmp, running_service(
                Path(tmp) / "assistant.sqlite") as port, sync_playwright() as driver:
            api = AssistantAPI(port)
            thread = api.request(BASE + "/threads", {"title": "Locked synthetic scope"})["id"]
            previous = "Earlier confirmed synthetic text"
            api.chat(thread, previous)
            path = thread_path(thread)
            original_history = api.request(path)
            new = "Saved exactly once without its first response"
            base = f"http://127.0.0.1:{port}"
            browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 390 if stale else 1200, "height": 720})
            held, sends, checks = [], [], []
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/assistant")
            expect(page.locator("#messages")).to_contain_text(previous)

            def lose_response_after_save(route):
                if route.request.method == "POST":
                    sends.append(route.request.post_data_json)
                    self.assertEqual(route.fetch().status, 200)
                    route.abort()
                else:
                    route.continue_()

            def hold_history(route):
                if route.request.method == "GET":
                    held.append(route)
                else:
                    route.continue_()

            def exact_read(route):
                checks.append(route.request.url)
                route.continue_()

            page.route(base + path, hold_history)
            page.route(base + path + "/turns", lose_response_after_save)
            page.route(base + path + "/turns/*", exact_read)
            try:
                page.locator("#prompt").fill(new)
                with page.expect_request(lambda req: req.method == "GET" and req.url == base + path):
                    page.keyboard.press("Control+Enter")
                expect(page.locator("#notice")).to_have_text("已核对：这条消息已经保存，无需重发。")
                expect(page.locator("#send")).to_be_enabled()
                expect(page.locator("#prompt")).to_have_value("")
                expect(page.locator("#messages").get_by_text(previous, exact=True)).to_have_count(1)
                expect(page.locator("#messages").get_by_text(new, exact=True)).to_have_count(1)
                self.assertEqual(len(sends), 1)
                self.assertEqual(checks, [base + path + "/turns/" + sends[0]["id"]])
                complete = api.request(path)
                self.assertEqual([m["text"] for m in complete["messages"] if m["role"] == "user"], [previous, new])
                self.assertEqual(len(held), 1)
                with page.expect_request_finished(lambda req: req.method == "GET" and req.url == base + path):
                    held.pop(0).fulfill(json=original_history if stale else complete)
                page.evaluate("() => new Promise(next => requestAnimationFrame(() => requestAnimationFrame(next)))")
                expect(page.locator("#messages").get_by_text(new, exact=True)).to_have_count(1)
                self.assertFalse(errors)
            finally:
                for route in held:
                    route.abort()
                browser.close()


if __name__ == "__main__":
    unittest.main()
