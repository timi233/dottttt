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
        # Observe the exact POST at the existing five-second UI assertion.
        # Do not wait twice, log draft content, or issue a diagnostic request.
        target = self.url + BASE + "/threads"
        phases = []
        def record(event, request):
            if request.url == target and request.method == "POST" and len(phases) < 12:
                phases.append(event)
        self.page.on("request", lambda req: record("requested", req))
        self.page.on("response", lambda res: record(f"headers-{res.status}", res.request))
        self.page.on("requestfinished", lambda req: record("finished", req))
        self.page.on("requestfailed", lambda req: record("failed", req))
        self.page.locator("#newForm button").click()
        try:
            expect(self.page.locator("#chatTitle")).to_have_text("Synthetic new empty conversation")
        except AssertionError as exc:
            exc.add_note("New conversation POST phases: " + (", ".join(phases) or "not observed"))
            raise
        expect(self.prompt).to_have_value("")
        self.select("Synthetic scoped B")
        expect(self.prompt).to_have_value("Different unfinished draft for B")
        self.assertEqual(self.users(self.a), [])
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_delayed_create_with_lost_receipt(self):
        self.check_uncertain_create('disconnect')

    def test_delayed_create_with_503_after_commit(self):
        self.check_uncertain_create('unavailable')

    def test_created_thread_with_malformed_200_reply(self):
        self.check_uncertain_create('malformed')

    def test_same_named_old_row_is_not_a_create_receipt(self):
        self.check_uncertain_create('old_row')

    def check_uncertain_create(self, outcome):
        self.select("Synthetic scoped B")
        self.prompt.fill("Unsent in B")
        name = "Synthetic scoped A"  # Existing names cannot be used to identify the new row.
        self.page.locator("#title").fill(name)
        target = self.url + BASE + "/threads"
        held = []

        def hold(route):
            self.assertEqual(route.request.method, "POST")
            held.append(route)
        self.page.route(target, hold)
        button = self.page.locator("#newForm button")
        button.click()
        expect(button).to_have_text("正在新建…")
        expect(button).to_be_disabled()
        expect(self.page.locator("#notice")).to_contain_text("收到确认后会切换")
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B")
        expect(self.prompt).to_have_value("Unsent in B")
        [route] = held
        self.assertTrue(route.fetch().ok)  # Actual SQLite write commits before loss.
        if outcome == 'unavailable':
            route.fulfill(status=503, json={"error": "Synthetic late 503"})
        elif outcome == 'malformed':
            route.fulfill(status=200, content_type="application/json", body="{")
        elif outcome == 'old_row':
            route.fulfill(status=200, json={"id": self.a, "title": name})
        else:
            self.assertEqual(outcome, 'disconnect')
            route.abort()
        expect(self.page.locator("#notice")).to_contain_text("不要重复创建")
        expect(self.page.get_by_role("button", name=name, exact=True)).to_have_count(2)
        expect(button).to_be_enabled()
        expect(self.page.locator("#title")).to_have_value(name)
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B")
        expect(self.prompt).to_have_value("Unsent in B")
        self.assertEqual(len(held), 1)
        rows = self.api.request(BASE)["threads"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(self.users(self.b), [])
        self.assertFalse(self.errors)

    def test_rejected_create_preserves_source_and_reports_real_400(self):
        self.select("Synthetic scoped B")
        self.prompt.fill("Preserved draft")
        self.page.locator("#title").fill("Keep my proposed title")
        dispatched = []
        def invalid(route):
            # Drive the actual server's input validation beyond the UI maxlength.
            response = route.fetch(post_data={"title": "X" * 161})
            dispatched.append(response.status)
            route.fulfill(response=response)
        self.page.route(self.url + BASE + "/threads", invalid)
        button = self.page.locator("#newForm button")
        button.click()
        expect(self.page.locator("#notice")).to_have_text("title 缺失、为空或过长")
        expect(button).to_be_enabled()
        expect(self.page.locator("#chatTitle")).to_have_text("Synthetic scoped B")
        expect(self.prompt).to_have_value("Preserved draft")
        expect(self.page.locator("#title")).to_have_value("Keep my proposed title")
        self.assertEqual(dispatched, [400])
        self.assertEqual(len(self.api.request(BASE)["threads"]), 2)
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
