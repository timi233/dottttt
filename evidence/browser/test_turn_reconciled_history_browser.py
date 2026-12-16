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
