"""Conversation drafts and unconfirmed requests stay bound to their own thread."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, thread_path
from test_task_alerts import running_service


class ConversationDraftScopeBrowser(unittest.TestCase):
    def setUp(self):
        chrome = os.environ.get("CHROME")
        if not chrome:
            self.skipTest("set CHROME to an installed Chromium")
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="conversation-drafts-")))
        port = self.enterContext(running_service(tmp / "assistant.sqlite"))
        self.api = AssistantAPI(port)
        self.a, self.b = [self.api.request(BASE + "/threads", {"title": label})["id"]
                          for label in ("Synthetic scoped A", "Synthetic scoped B")]
        self.url = f"http://127.0.0.1:{port}"
        driver = self.enterContext(sync_playwright())
        browser = driver.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 920, "height": 720})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.goto(self.url + "/assistant")
        self.select("Synthetic scoped A")
        self.prompt = self.page.locator("#prompt")

    def select(self, title):
        self.page.get_by_role("button", name=title, exact=True).click()
        expect(self.page.locator("#chatTitle")).to_have_text(title)
        expect(self.page.locator("#messages")).not_to_contain_text("读取历史记录")

    def users(self, thread):
        return [m["text"] for m in self.api.request(thread_path(thread))["messages"] if m["role"] == "user"]

    def test_ordinary_drafts_do_not_follow_the_user_to_another_conversation(self):
        self.prompt.fill("Draft for A only  ")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("")
        self.prompt.fill("Different unfinished draft for B")
        self.select("Synthetic scoped A")
        expect(self.prompt).to_have_value("Draft for A only  ")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("Different unfinished draft for B")
        self.page.locator("#title").fill("Synthetic new empty conversation")
        self.page.locator("#newForm button").click()
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic new empty conversation")
        expect(self.prompt).to_have_value("")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("Different unfinished draft for B")
        self.assertEqual(self.users(self.a), [])
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_retry_after_other_conversation_turn_keeps_the_original_operation(self):
        original = "Request A was saved before its connection failed"
        unrelated = "A separate message in B"
        path = self.url + thread_path(self.a) + "/turns"
        attempts, reads = [], []

        def first_writes_but_loses_reply(route):
            if route.request.method != "POST":
                return route.continue_()
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                self.assertEqual(route.fetch().status, 200)
                return route.abort()
            return route.continue_()

        def first_status_fails(route):
            reads.append(route.request.url)
            route.fulfill(status=503, json={"error": "Synthetic status interruption"})

        self.page.route(path, first_writes_but_loses_reply)
        self.page.route(path + "/*", first_status_fails)
        self.prompt.fill(original)
        self.page.keyboard.press("Control+Enter")
        expect(self.page.locator("#notice")).to_contain_text("不要重复发送")
        expect(self.page.locator("#send")).to_be_enabled()
        expect(self.prompt).to_have_value(original)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(reads, [path + "/" + attempts[0]["id"]])
        self.assertEqual(self.users(self.a), [original])

        self.select("Synthetic scoped B")
        self.prompt.fill(unrelated)
        self.page.keyboard.press("Control+Enter")
        expect(self.page.locator("#messages")).to_contain_text(unrelated)
        expect(self.prompt).to_have_value("")
        self.select("Synthetic scoped A")
        # Even if an older client lost the draft, re-entering it explicitly
        # must not erase the in-memory operation binding for conversation A.
        self.prompt.fill(original)
        self.page.keyboard.press("Control+Enter")
        expect(self.prompt).to_have_value("")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.users(self.a), [original])
        self.assertEqual(self.users(self.b), [unrelated])
        self.assertFalse(self.errors)


if __name__ == "__main__":
    unittest.main()
